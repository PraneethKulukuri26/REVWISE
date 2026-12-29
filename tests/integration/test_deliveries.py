"""An approved Slack message is sent once, by an administrator, exactly as it was shown."""

import json
from datetime import timedelta

import httpx2 as httpx
import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from packages.agent.rules_only import RulesOnlyProvider
from packages.agent.runner import run_next
from packages.contracts.enums import Role
from packages.domain import models as m
from tests.integration.helpers import API, FakeEmbedder

pytestmark = pytest.mark.integration
TENANT = "tn_hydraflow"
APPROVE = {"decision": "APPROVED", "reason": "Fit Revision C; the manual will be corrected."}


@pytest.fixture
def case(connect, engine: Engine) -> str:
    """An open review case about the shaft seal."""
    client = connect(TENANT)
    body = {"question": "Can SEAL-204 Revision B be used on this machine?",
            "context": {"machine_serial": "PX40-1642", "as_of_date": "2026-12-29"}}  # fmt: skip
    id = client.post(f"{API}/investigations", json=body).json()["id"]
    while run_next(engine, FakeEmbedder(), RulesOnlyProvider):
        pass
    return client.post(f"{API}/investigations/{id}/review", json={}).json()["id"]


@pytest.fixture
def channel(monkeypatch, connect):
    """Slack, as a list of what arrived there. Its next answers can be set."""
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T000/B000/test")
    seen, answers = [], []

    def handle(request):
        seen.append(json.loads(request.content))
        answer = answers.pop(0) if answers else httpx.Response(200, text="ok")
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(
        "apps.api.deliveries.slack_client", lambda: httpx.Client(transport=httpx.MockTransport(handle))
    )
    return seen, answers


def approved(admin, case: str) -> dict:
    admin.post(f"{API}/reviews/{case}/decisions", json=APPROVE)
    return admin.post(f"{API}/reviews/{case}/slack-message").json()


def test_from_an_approved_case_to_the_channel(connect, case, channel, engine: Engine):
    seen, _ = channel
    admin, engineer = connect(TENANT, Role.ADMIN), connect(TENANT)
    assert admin.post(f"{API}/reviews/{case}/slack-message").status_code == 403  # nobody has decided yet
    draft = approved(admin, case)
    assert draft["kind"] == "SLACK_MESSAGE" and seen == []  # wording it sends nothing
    text = json.dumps(draft["draft"])
    for part in ("Fit Revision C", "SEAL-204", "SP-04 step 3", "PX-40 Service Manual"):
        assert part in text
    url = f"{API}/drafts/{draft['draft_id']}/delivery"
    assert engineer.post(f"{API}/reviews/{case}/slack-message").status_code == 403
    assert engineer.post(url, json={}).status_code == 403 and engineer.get(url).status_code == 403
    assert connect("tn_sandbox", Role.ADMIN).post(url, json={}).status_code == 404
    assert admin.get(url).json() is None and seen == []

    assert admin.post(url, json={}).json()["state"] == "SENT"
    assert seen == [draft["draft"]["message"]]
    assert admin.post(url, json={"again": True}).json()["error"]["code"] == "ALREADY_SENT"
    assert len(seen) == 1 and admin.get(url).json()["state"] == "SENT"
    with Session(engine) as session:
        actions = session.scalars(
            select(m.AuditEvent.action).where(m.AuditEvent.subject_id == draft["draft_id"])
            .order_by(m.AuditEvent.created_at)
        ).all()  # fmt: skip
    assert actions == ["draft.slack_message", "slack.requested", "slack.sent"]


def test_after_a_refusal_it_can_be_sent_again(connect, case, channel):
    seen, answers = channel
    answers.append(httpx.Response(404, text="no_service"))
    admin = connect(TENANT, Role.ADMIN)
    url = f"{API}/drafts/{approved(admin, case)['draft_id']}/delivery"
    failed = admin.post(url, json={}).json()
    assert failed["state"] == "FAILED" and "no_service" in failed["error"]
    assert admin.post(url, json={}).json()["state"] == "SENT" and len(seen) == 2


def test_an_unclear_outcome_is_never_repeated_silently(connect, case, channel, engine: Engine):
    seen, answers = channel
    answers.append(httpx.ReadTimeout("slow"))
    admin = connect(TENANT, Role.ADMIN)
    id = approved(admin, case)["draft_id"]
    url = f"{API}/drafts/{id}/delivery"
    assert admin.post(url, json={}).json()["state"] == "UNKNOWN"
    assert admin.post(url, json={}).json()["error"]["code"] == "MAY_HAVE_ARRIVED" and len(seen) == 1
    with Session(engine) as session, session.begin():  # as if the server had stopped while sending
        sent = m.Delivery.started_at - timedelta(minutes=5)
        session.execute(
            update(m.Delivery).where(m.Delivery.draft_id == id).values(state="SENDING", started_at=sent)
        )
    assert admin.get(url).json()["state"] == "UNKNOWN"
    assert admin.post(url, json={"again": True}).json()["state"] == "SENT" and len(seen) == 2


def test_without_a_webhook_there_is_only_the_draft(connect, case, monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "")
    admin = connect(TENANT, Role.ADMIN)
    id = approved(admin, case)["draft_id"]
    assert admin.get(f"{API}/deliveries/slack").json() == {"configured": False}
    assert admin.post(f"{API}/drafts/{id}/delivery", json={}).json()["error"]["code"] == "NOT_CONFIGURED"


def test_other_drafts_cannot_be_sent(connect, case, channel):
    admin = connect(TENANT, Role.ADMIN)
    approved(admin, case)
    other = admin.post(f"{API}/reviews/{case}/notification", json={}).json()["draft_id"]
    assert admin.post(f"{API}/drafts/{other}/delivery", json={}).status_code == 404 and channel[0] == []
