"""Send an approved draft to Slack. Nothing else in REVWISE sends anything to other people."""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import uuid4

import httpx2 as httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apps.api.auth import allowed
from apps.api.errors import ApiError
from packages import config
from packages.access import Caller
from packages.contracts import investigations as c
from packages.contracts.enums import DeliveryState, DraftKind
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.integrations import slack

router = APIRouter(prefix="/api/v1", tags=["deliveries"])
Send = Annotated[Caller, Depends(allowed("comms:send"))]
STUCK_AFTER = timedelta(minutes=1)


def slack_client() -> httpx.Client:
    return httpx.Client(timeout=10, follow_redirects=False)


@router.get("/deliveries/slack")
def slack_status(caller: Send) -> dict[str, bool]:
    return {"configured": slack.usable(config.slack_webhook())}


@router.get("/drafts/{draft_id}/delivery")
def get_delivery(request: Request, caller: Send, draft_id: str) -> c.Delivery | None:
    with tenant_session(request.app.state.engine, caller.tenant_id) as session:
        found = _find(session, draft_id)
        return _shown(found) if found else None


@router.post("/drafts/{draft_id}/delivery")
def send_to_slack(request: Request, caller: Send, draft_id: str, body: c.DeliveryRequest) -> c.Delivery:
    """Send exactly the stored text. A draft is sent once; a second try needs a clear reason."""
    url, engine = config.slack_webhook(), request.app.state.engine
    if not slack.usable(url):
        raise ApiError(409, "NOT_CONFIGURED", "Slack is not set up. Put SLACK_WEBHOOK_URL in the settings.")
    now = datetime.now(UTC)
    with tenant_session(engine, caller.tenant_id) as session:
        # Two clicks at the same moment wait for each other.
        session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"deliver:{draft_id}", 0))))
        query = select(m.Draft).where(m.Draft.id == draft_id, m.Draft.kind == DraftKind.SLACK_MESSAGE)
        draft = session.scalar(query)
        if draft is None:
            raise ApiError(404, "NOT_FOUND", "The Slack draft was not found.")
        delivery = _find(session, draft_id)
        state = delivery and _state(delivery, now)
        if state in (DeliveryState.SENT, DeliveryState.SENDING):
            raise ApiError(409, "ALREADY_SENT", "This message has already been sent.")
        if state == DeliveryState.UNKNOWN and not body.again:
            message = (
                "It is not known whether this message arrived. Look in the channel before sending it again."
            )
            raise ApiError(409, "MAY_HAVE_ARRIVED", message)
        if delivery is None:
            delivery = m.Delivery(tenant_id=caller.tenant_id, id=f"dl_{uuid4().hex}", draft_id=draft_id)
            session.add(delivery)
        delivery.state, delivery.error = DeliveryState.SENDING, None
        delivery.sent_by, delivery.started_at, delivery.finished_at = caller.user_id, now, None
        payload = draft.body["message"]
        session.add(m.audit(caller.tenant_id, caller.user_id, "slack.requested", draft_id, {}))
    # Stored before anything leaves, so a crash from here on cannot lead to a silent second message.
    outcome, error = slack.post(url, payload, slack_client())
    with tenant_session(engine, caller.tenant_id) as session:
        delivery = _find(session, draft_id)
        delivery.state, delivery.error = outcome, error or None
        delivery.finished_at = datetime.now(UTC)
        action = f"slack.{outcome.lower()}"
        session.add(
            m.audit(caller.tenant_id, caller.user_id, action, draft_id, {"error": error} if error else {})
        )
        return _shown(delivery)


def _find(session: Session, draft_id: str) -> m.Delivery | None:
    return session.scalar(select(m.Delivery).where(m.Delivery.draft_id == draft_id))


def _state(delivery: m.Delivery, now: datetime) -> DeliveryState:
    """A delivery that never reported back may have arrived."""
    if delivery.state == DeliveryState.SENDING and delivery.started_at < now - STUCK_AFTER:
        return DeliveryState.UNKNOWN
    return DeliveryState(delivery.state)


def _shown(delivery: m.Delivery) -> c.Delivery:
    state = _state(delivery, datetime.now(UTC))
    return c.Delivery(state=state, error=delivery.error, started_at=delivery.started_at)
