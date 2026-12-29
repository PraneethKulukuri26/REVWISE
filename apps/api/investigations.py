"""Ask questions, follow the investigation, and decide the review cases it leads to."""

import json
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apps.api.auth import allowed
from apps.api.documents import Access, _access
from apps.api.errors import ApiError
from packages import config
from packages.access import Caller
from packages.contracts import investigations as c
from packages.contracts.enums import AnswerStatus, InvestigationState, ReviewState
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.tools import service
from packages.tools.service import ToolContext, ToolProblem

router = APIRouter(prefix="/api/v1", tags=["investigations"])
MAX_WAITING = 20  # per tenant, because every investigation may cost money
STREAM_SECONDS = 330  # a little longer than an investigation may take
_FINAL = (InvestigationState.COMPLETED, InvestigationState.FAILED)
_HTTP_STATUS = {"NOT_FOUND": 404, "FORBIDDEN": 403, "INVALID_ARGUMENT": 409, "AMBIGUOUS_MATCH": 409}

Read = Annotated[Access, _access("investigation:read")]
Create = Annotated[Access, _access("investigations:create")]
ReadReviews = Annotated[Access, _access("reviews:read")]
Decide = Annotated[Access, _access("reviews:decide")]


@router.post("/investigations", status_code=202)
def start(access: Create, body: c.InvestigationRequest) -> c.Queued:
    """Queue a question. Follow it with the events or by reading the investigation."""
    session, caller = access.session, access.caller
    waiting = select(func.count()).select_from(m.Investigation).where(m.Investigation.state.not_in(_FINAL))
    if session.scalar(waiting) >= MAX_WAITING:
        raise ApiError(429, "TOO_MANY_WAITING", "Too many investigations are waiting. Try again later.")
    if limit := config.questions_per_day():
        since = datetime.now(UTC) - timedelta(days=1)
        recent = select(func.count()).select_from(m.Investigation).where(m.Investigation.created_at > since)
        if session.scalar(recent) >= limit:
            message = f"This workspace may ask {limit} questions in 24 hours. Try again tomorrow."
            raise ApiError(429, "DAILY_LIMIT", message)
    if chosen := body.context.document_ids:
        if len(service.published_names(session, chosen)) < len(set(chosen)):
            message = "A chosen document does not exist or is not published."
            raise ApiError(422, "UNKNOWN_DOCUMENT", message)
        body.context.document_ids = sorted(set(chosen))
    tenant = session.get_one(m.Tenant, caller.tenant_id)
    today = datetime.now(ZoneInfo(tenant.config.get("timezone", "UTC"))).date()
    investigation = m.Investigation(
        tenant_id=caller.tenant_id,
        id=f"inv_{uuid4().hex}",
        actor_id=caller.user_id,
        question=body.question,
        context=body.context.model_dump(mode="json", exclude_none=True),
        as_of=body.context.as_of_date or today,
        state=InvestigationState.QUEUED,
        attempts=0,
    )
    session.add(investigation)
    session.flush()
    session.add(m.audit(caller.tenant_id, caller.user_id, "investigation.created", investigation.id, {}))
    return c.Queued(id=investigation.id, state=InvestigationState.QUEUED)


@router.get("/investigations")
def list_investigations(
    access: Read,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> c.InvestigationList:
    total = access.session.scalar(select(func.count()).select_from(m.Investigation))
    rows = access.session.scalars(
        select(m.Investigation)
        .order_by(m.Investigation.created_at.desc(), m.Investigation.id)
        .limit(limit)
        .offset(offset)
    )
    return c.InvestigationList(items=[c.InvestigationSummary(**_summary(i)) for i in rows], total=total)


@router.get("/investigations/{investigation_id}")
def get_investigation(access: Read, investigation_id: str) -> c.InvestigationDetail:
    i = _investigation(access.session, investigation_id)
    review = select(m.ReviewCase.id).where(m.ReviewCase.investigation_id == i.id)
    names = ("context", "as_of", "answer", "error_code", "error_message", "provider", "model_id",
             "prompt_version", "usage")  # fmt: skip
    return c.InvestigationDetail(
        **_summary(i),
        **{name: getattr(i, name) for name in names},
        documents=service.published_names(access.session, i.context.get("document_ids", ())),
        trace=[c.TraceEvent.model_validate(e) for e in _events(access.session, i.id, 0)],
        review_case_id=access.session.scalar(review),
    )


@router.get("/investigations/{investigation_id}/events", response_class=StreamingResponse)
def stream_events(
    request: Request, caller: Annotated[Caller, Depends(allowed("investigation:read"))], investigation_id: str
) -> StreamingResponse:
    """Server-sent events: one `tool` event per call, then one `done` event."""
    engine = request.app.state.engine
    with tenant_session(engine, caller.tenant_id) as session:
        _investigation(session, investigation_id)

    def follow() -> Iterator[str]:
        position, stop_at = 0, time.monotonic() + STREAM_SECONDS
        while time.monotonic() < stop_at:
            with tenant_session(engine, caller.tenant_id) as session:
                # Read the state first: events written before it was final are then never missed.
                i = _investigation(session, investigation_id)
                summary = c.InvestigationSummary(**_summary(i)).model_dump(mode="json")
                events = _events(session, investigation_id, position)
            for e in events:
                position = e.position
                data = {"position": e.position, "tool": e.tool, "input": e.input, "is_error": e.is_error,
                        "status": (e.output.get("result") or {}).get("status")}  # fmt: skip
                yield _event("tool", data)
            if summary["state"] in _FINAL:
                yield _event("done", summary)
                return
            time.sleep(0.5)

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    return StreamingResponse(follow(), media_type="text/event-stream", headers=headers)


@router.post("/investigations/{investigation_id}/review")
def open_review(
    request: Request,
    caller: Annotated[Caller, Depends(allowed("reviews:create"))],
    investigation_id: str,
    body: c.ReviewRequest,
) -> c.ReviewCase:
    """Open a review case, or return the one this investigation already has."""
    engine = request.app.state.engine
    with tenant_session(engine, caller.tenant_id) as session:
        i = _investigation(session, investigation_id)
        if i.state != InvestigationState.COMPLETED:
            raise ApiError(409, "NOT_FINISHED", "The investigation has no answer yet.")
        summary, conflicts = body.summary or i.answer["summary"], [x["id"] for x in i.answer["conflicts"]]
    made = _use(request, caller, service.create_engineering_review, summary=summary[:1000],
                conflict_ids=conflicts, priority=body.priority,
                investigation_id=investigation_id)  # fmt: skip
    with tenant_session(engine, caller.tenant_id) as session:
        return _named(request, [_review(session, made["review_case_id"])])[0]


@router.post("/investigations/{investigation_id}/report")
def make_report(
    request: Request, caller: Annotated[Caller, Depends(allowed("reports:create"))], investigation_id: str
) -> c.DraftResult:
    """Draft an impact report. Nothing is sent."""
    made = _use(request, caller, service.generate_impact_report, investigation_id=investigation_id)
    return c.DraftResult(**made)


@router.get("/reviews")
def list_reviews(
    request: Request,
    access: ReadReviews,
    state: ReviewState | None = None,
    assigned: Literal["me", "nobody"] | None = None,
) -> list[c.ReviewCase]:
    query = select(m.ReviewCase).order_by(m.ReviewCase.created_at.desc(), m.ReviewCase.id).limit(200)
    if state:
        query = query.where(m.ReviewCase.state == state)
    if assigned:
        wanted = access.caller.user_id if assigned == "me" else None
        query = query.where(m.ReviewCase.assignee_id.is_not_distinct_from(wanted))
    return _named(request, access.session.scalars(query).all())


@router.get("/reviews/{review_id}")
def get_review(request: Request, access: ReadReviews, review_id: str) -> c.ReviewCase:
    return _named(request, [_review(access.session, review_id)])[0]


@router.get("/reviews/{review_id}/history")
def get_review_history(request: Request, access: ReadReviews, review_id: str) -> list[c.ReviewEvent]:
    """Who did what with this case, oldest first."""
    review = _review(access.session, review_id)
    events = access.session.scalars(
        select(m.AuditEvent)
        .where(m.AuditEvent.subject_id == review.id)
        .order_by(m.AuditEvent.created_at, m.AuditEvent.id)
    ).all()
    names = people(request, {e.actor_id for e in events})
    return [
        c.ReviewEvent(action=e.action, actor=names[e.actor_id], detail=e.detail, created_at=e.created_at)
        for e in events
    ]


@router.post("/reviews/{review_id}/assignment")
def assign(request: Request, access: Decide, review_id: str, body: c.Assignment) -> c.ReviewCase:
    """Take a case, also from someone else, or give it back. It decides nothing."""
    session, caller = access.session, access.caller
    review = _review(session, review_id, lock=True)
    if review.state in (ReviewState.APPROVED, ReviewState.REJECTED):
        raise ApiError(409, "ALREADY_DECIDED", "This review case has already been decided.")
    wanted = caller.user_id if body.assigned else None
    if review.assignee_id != wanted:
        _audit(session, caller, "review.assigned" if wanted else "review.released", review, {})
        review.assignee_id = wanted
        session.flush()
    return _named(request, [review])[0]


@router.post("/reviews/{review_id}/decisions")
def decide(request: Request, access: Decide, review_id: str, body: c.Decision) -> c.ReviewCase:
    """Record a person's decision. It does not change any document or engineering record."""
    session, caller = access.session, access.caller
    review = _review(session, review_id, lock=True)
    if review.state in (ReviewState.APPROVED, ReviewState.REJECTED):
        raise ApiError(409, "ALREADY_DECIDED", "This review case has already been decided.")
    review.state, review.reason = body.decision, body.reason
    review.decided_by, review.decided_at = caller.user_id, datetime.now(UTC)
    detail = {"reason": body.reason, "rule_set_version": service.RULE_SET_VERSION}
    _audit(session, caller, f"review.{body.decision.lower()}", review, detail)
    session.flush()
    return _named(request, [review])[0]


@router.post("/reviews/{review_id}/notification")
def draft_notification(
    request: Request,
    caller: Annotated[Caller, Depends(allowed("comms:draft"))],
    review_id: str,
    body: c.NotificationRequest,
) -> c.DraftResult:
    """Draft a dealer notification for an approved case. There is no way to send it from here."""
    made = _use(request, caller, service.draft_dealer_notification, review_case_id=review_id,
                audience_context=body.audience_context)  # fmt: skip
    return c.DraftResult(**made)


@router.post("/reviews/{review_id}/slack-message")
def draft_slack_message(
    request: Request, caller: Annotated[Caller, Depends(allowed("comms:draft"))], review_id: str
) -> c.DraftResult:
    """Word a Slack message for an approved case. Sending it is a separate step (apps/api/deliveries.py)."""
    return c.DraftResult(**_use(request, caller, service.draft_slack_message, review_case_id=review_id))


# --- helpers -------------------------------------------------------------------------------------


def _use(request: Request, caller: Caller, tool: Any, **arguments: Any) -> dict[str, Any]:
    """Run a tool with the caller's own rights, so the API and MCP follow the same rules."""
    context = ToolContext(request.app.state.engine, request.app.state.embedder, caller)
    try:
        return tool(context, **arguments)["result"]["data"]
    except ToolProblem as problem:
        raise ApiError(_HTTP_STATUS.get(problem.code, 409), problem.code, str(problem)) from problem


def _audit(session: Session, caller: Caller, action: str, review: m.ReviewCase, detail: dict) -> None:
    session.add(
        m.AuditEvent(
            tenant_id=caller.tenant_id,
            id=f"ae_{uuid4().hex}",
            actor_id=caller.user_id,
            action=action,
            subject_id=review.id,
            detail={"investigation_id": review.investigation_id} | detail,
        )
    )


def people(request: Request, ids: set[str]) -> dict[str, str]:
    """Names for user ids that were found in the caller's own tenant. Tenants cannot read the user table."""
    with Session(request.app.state.engine) as session:
        return dict(session.execute(select(m.User.id, m.User.display_name).where(m.User.id.in_(ids))).all())


def _named(request: Request, reviews: Sequence[m.ReviewCase]) -> list[c.ReviewCase]:
    def ids(r: m.ReviewCase) -> set[str]:
        return {x for x in (r.created_by, r.assignee_id, r.decided_by) if x}

    names = people(request, set().union(*map(ids, reviews)))
    return [
        c.ReviewCase.model_validate(r).model_copy(update={"people": {x: names[x] for x in ids(r)}})
        for r in reviews
    ]


def _investigation(session: Session, id: str) -> m.Investigation:
    found = session.scalar(select(m.Investigation).where(m.Investigation.id == id))
    if found is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return found


def _review(session: Session, id: str, lock: bool = False) -> m.ReviewCase:
    query = select(m.ReviewCase).where(m.ReviewCase.id == id)
    found = session.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return found


def _events(session: Session, investigation_id: str, after: int) -> list[m.ToolEvent]:
    query = select(m.ToolEvent).where(
        m.ToolEvent.investigation_id == investigation_id, m.ToolEvent.position > after
    )
    return list(session.scalars(query.order_by(m.ToolEvent.position)))


def _summary(i: m.Investigation) -> dict[str, Any]:
    failed = i.state == InvestigationState.FAILED
    status = AnswerStatus.PROCESSING_ERROR if failed else (i.answer or {}).get("status")
    names = ("id", "question", "state", "created_at", "finished_at")
    return {name: getattr(i, name) for name in names} | {"status": status}


def _event(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
