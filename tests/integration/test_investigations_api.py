"""From question to human decision through the API, with the worker in between."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from packages.agent.rules_only import RulesOnlyProvider
from packages.agent.runner import MAX_ATTEMPTS, configured_provider, run_next
from packages.contracts.enums import Role
from packages.domain import models as m
from packages.observability import JsonLines
from packages.retrieval.index import reindex
from tests.integration.helpers import API, FakeEmbedder, ScriptedModel, answer

pytestmark = pytest.mark.integration
TENANT = "tn_hydraflow"
QUESTION = {
    "question": "Can SEAL-204 Revision B be used on this machine?",
    "context": {"machine_serial": "PX40-1642", "as_of_date": "2026-12-29"},
}
SEAL = {"machine_serial": "PX40-1642", "part_number": "SEAL-204", "revision": "B"}
CHECK = [("check_serial_applicability", SEAL)]


@pytest.fixture
def work(engine: Engine):
    def drain(provider_for=RulesOnlyProvider) -> None:
        while run_next(engine, FakeEmbedder(), provider_for):
            pass

    return drain


def start(client, body=QUESTION) -> str:
    response = client.post(f"{API}/investigations", json=body)
    assert response.status_code == 202, response.json()
    return response.json()["id"]


def test_from_question_to_decision(connect, work, engine: Engine):
    engineer, admin = connect(TENANT), connect(TENANT, Role.ADMIN)
    url = f"{API}/investigations/{start(engineer)}"
    assert engineer.get(url).json()["state"] == "QUEUED"
    assert engineer.post(f"{url}/review", json={}).status_code == 409  # no answer yet
    work()

    done = engineer.get(url).json()
    assert (done["state"], done["status"]) == ("COMPLETED", "REVIEW_REQUIRED")
    assert (done["provider"], done["model_id"]) == ("rules", "rules-only")
    assert len(done["trace"]) == 3 and done["answer"]["assumptions"] == []
    assert done["trace"][0]["id"] in done["answer"]["rule_trace_ids"]
    cited = done["answer"]["evidence"][0]
    assert engineer.get(f"{API}/evidence/{cited['id']}").json()["quote"] == cited["quote"]

    with engineer.stream("GET", f"{url}/events") as stream:
        lines = [line for line in stream.iter_lines() if line]
    assert [line for line in lines if line.startswith("event:")] == ["event: tool"] * 3 + ["event: done"]
    assert json.loads(lines[-1].removeprefix("data: "))["status"] == "REVIEW_REQUIRED"

    changed = engineer.post(f"{API}/investigations", json=QUESTION | {"context": {"change_ref": "ECN-0241"}})
    assert changed.status_code == 202
    review = engineer.post(f"{url}/review", json={"priority": "HIGH"}).json()
    assert (review["state"], review["conflict_ids"]) == ("PENDING", [done["answer"]["conflicts"][0]["id"]])
    assert engineer.post(f"{url}/review", json={}).json()["id"] == review["id"]
    assert engineer.get(url).json()["review_case_id"] == review["id"]
    decide = f"{API}/reviews/{review['id']}/decisions"
    notify = f"{API}/reviews/{review['id']}/notification"
    approve = {"decision": "APPROVED", "reason": "Fit Revision C; the manual will be corrected."}
    assert engineer.post(decide, json=approve).status_code == 403
    assert admin.post(notify, json={}).status_code == 403  # not approved yet
    assert admin.post(decide, json={"decision": "APPROVED", "reason": ""}).status_code == 422
    assert admin.post(decide, json=approve | {"decision": "NEEDS_INFO"}).json()["state"] == "NEEDS_INFO"
    assert admin.post(decide, json=approve).json()["state"] == "APPROVED"
    assert admin.post(decide, json=approve | {"decision": "REJECTED"}).status_code == 409

    draft = admin.post(notify, json={"audience_context": "Dealers in the north"}).json()
    assert draft["draft"]["notice"].startswith("DRAFT - NOT SENT")
    assert draft["draft"]["decision"] == approve["reason"]
    assert admin.post(notify, json={"audience_context": "Dealers in the north"}).json() == draft
    report = engineer.post(f"{url}/report").json()["draft"]
    assert (report["status"], report["required_approver"]) == ("REVIEW_REQUIRED", "ADMIN")
    assert len(report["trace"]["tool_calls"]) == 3 and report["evidence"]
    (seal,) = report["affected"]
    assert seal["part_number"] == "SEAL-204" and {r["revision"] for r in seal["revisions"]} >= {"B", "C"}
    assert {p["procedure"] for p in seal["procedures"]} == {"SP-04", "SP-05"}
    assert {x["document"].split(",")[0] for x in seal["listed_in"]} == {
        "PX-40 Parts Catalog",
        "PX-40 BOM export",
    }
    trace = report["trace"]
    assert trace["authority_policy_version"] == "authority-1" and trace["review_case_id"] == review["id"]
    assert trace["rule_results"][0]["status"] == "REVIEW_REQUIRED"
    assert report["workspace"].startswith("HydraFlow") and report["requested_by"].startswith("usr_")
    assert [e["action"] for e in trace["audit_events"]] == [
        "investigation.created", "review.created", "review.needs_info", "review.approved"
    ]  # fmt: skip
    assert trace["rule_results"][0]["change_notices"][0]["change_ref"] == "ECN-0241"
    with Session(engine) as session:
        actions = session.scalars(
            select(m.AuditEvent.action)
            .where(m.AuditEvent.tenant_id == TENANT)
            .order_by(m.AuditEvent.created_at)
        ).all()
    assert actions == [
        "investigation.created", "investigation.created", "review.created", "review.needs_info",
        "review.approved", "draft.dealer_notification", "draft.impact_report",
    ]  # fmt: skip


def test_a_question_can_be_limited_to_chosen_documents(connect, work, engine: Engine, storage):
    reindex(engine, storage, FakeEmbedder())
    client = connect(TENANT)
    listed = client.get(f"{API}/documents", params={"published": True, "limit": 100}).json()["items"]
    assert {"dv_man-r2", "dv_ecn-0241"} <= {d["id"] for d in listed} and all(d["published"] for d in listed)
    assert client.get(f"{API}/documents", params={"published": False}).json()["items"] == []

    def body(*ids: str) -> dict:
        return {"question": "What does it say about casing screws?", "context": {"document_ids": list(ids)}}

    id = start(client, body("dv_man-r2", "dv_man-r2"))
    work()
    done = client.get(f"{API}/investigations/{id}").json()
    assert done["documents"] == {"dv_man-r2": "PX-40 Service Manual, Revision 2"}
    found = done["trace"][0]["output"]["evidence"]
    assert found and {e["document_id"] for e in found} == {"dv_man-r2"}
    report = client.post(f"{API}/investigations/{id}/report").json()["draft"]
    assert report["context"] == {"searched only in": "PX-40 Service Manual, Revision 2"}

    for wrong in (body("dv_x"), body("dv_man-r2", "dv_x")):
        refused = client.post(f"{API}/investigations", json=wrong)
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, "UNKNOWN_DOCUMENT")
    assert connect("tn_sandbox").post(f"{API}/investigations", json=body("dv_man-r2")).status_code == 422
    assert client.post(f"{API}/investigations", json=body()).status_code == 422

    late = start(client, body("dv_cat-r4"))  # withdrawn before the work begins
    with Session(engine) as session, session.begin():
        run = update(m.ExtractionRun).where(m.ExtractionRun.document_version_id == "dv_cat-r4")
        session.execute(run.values(published=False))
    work()
    failed = client.get(f"{API}/investigations/{late}").json()
    assert (failed["state"], failed["error_code"]) == ("FAILED", "DOCUMENT_WITHDRAWN")
    with Session(engine) as session, session.begin():
        session.execute(run.values(published=True))


def test_a_review_case_can_be_taken_and_given_back(connect, work):
    engineer, admin = connect(TENANT), connect(TENANT, Role.ADMIN)
    investigation = start(engineer)
    work()
    case = engineer.post(f"{API}/investigations/{investigation}/review", json={}).json()
    url, me = f"{API}/reviews/{case['id']}", admin.get(f"{API}/me").json()["id"]

    def mine(who: str) -> bool:
        return case["id"] in [r["id"] for r in admin.get(f"{API}/reviews", params={"assigned": who}).json()]

    assert case["assignee_id"] is None and mine("nobody") and not mine("me")
    assert engineer.post(f"{url}/assignment", json={"assigned": True}).status_code == 403
    taken = admin.post(f"{url}/assignment", json={"assigned": True}).json()
    assert taken["assignee_id"] == me and taken["people"][me] and taken["state"] == "PENDING"
    assert mine("me") and not mine("nobody")
    admin.post(f"{url}/assignment", json={"assigned": True})  # nothing changes, so nothing is recorded
    assert admin.post(f"{url}/assignment", json={"assigned": False}).json()["assignee_id"] is None
    admin.post(f"{url}/decisions", json={"decision": "REJECTED", "reason": "Not a real conflict."})
    assert admin.post(f"{url}/assignment", json={"assigned": True}).status_code == 409
    history = engineer.get(f"{url}/history").json()
    assert [h["action"] for h in history] == [
        "review.created", "review.assigned", "review.released", "review.rejected"
    ]  # fmt: skip
    assert all(h["actor"] for h in history) and history[-1]["detail"]["reason"] == "Not a real conflict."
    assert connect("tn_sandbox", Role.ADMIN).get(f"{url}/history").status_code == 404
    assert (
        connect("tn_sandbox", Role.ADMIN).post(f"{url}/assignment", json={"assigned": True}).status_code
        == 404
    )


def test_what_a_change_notice_affects(connect):
    viewer = connect(TENANT, Role.VIEWER)
    found = viewer.get(f"{API}/documents/dv_ecn-0241/impact").json()
    assert (found["change_ref"], found["effective_date"]) == ("ECN-0241", "2026-11-01")
    assert "PX40-1600" in found["machines"] and "PX40-1642" in found["machines"]
    assert "PX40-1599" not in found["machines"] and "PX40-1500" not in found["machines"]
    (seal,) = found["changes"]
    assert (seal["part_number"], seal["from_revision"], seal["to_revision"]) == ("SEAL-204", "B", "C")
    assert {p["procedure"] for p in seal["procedures"]} == {"SP-04", "SP-05"}
    entries = {(x["document"], x["revision"]) for x in seal["listed_in"]}
    assert ("PX-40 Parts Catalog, Revision 4", "B") in entries  # the stale entry is found
    assert not any("Revision 3" in document for document, _ in entries)  # an old catalog does not count
    assert seal["conflicts"][0]["part_number"] == "SEAL-204"
    for client, id in ((viewer, "dv_man-r2"), (connect("tn_sandbox"), "dv_ecn-0241"), (viewer, "dv_x")):
        assert client.get(f"{API}/documents/{id}/impact").status_code == 404


def test_the_log_names_the_work_but_not_its_contents(connect, work, caplog):
    caplog.set_level(logging.INFO)
    client = connect(TENANT)
    answer = client.get(f"{API}/investigations/{start(client)}")
    work()
    client.get(f"{API}/investigations/inv_unknown")
    lines = [json.loads(JsonLines().format(r)) for r in caplog.records if hasattr(r, "fields")]
    requests = [x for x in lines if x["event"] == "request"]
    assert answer.headers["x-request-id"] in {x["request_id"] for x in requests}
    assert (requests[0]["method"], requests[0]["route"], requests[0]["status"]) == (
        "POST", "/api/v1/investigations", 202
    )  # fmt: skip
    assert (requests[-1]["route"], requests[-1]["error_code"]) == (
        "/api/v1/investigations/{investigation_id}", "NOT_FOUND"
    )  # fmt: skip
    (done,) = [x for x in lines if x["event"] == "investigation_finished"]
    assert (done["model_id"], done["call_count"], done["status"]) == ("rules-only", 3, "REVIEW_REQUIRED")
    assert len([x for x in lines if x["event"] == "tool_call"]) == 3
    text = json.dumps(lines)
    for secret in (TENANT, QUESTION["question"], "PX40-1642", client.headers["Authorization"].split()[1]):
        assert secret not in text


def test_the_answer_of_a_model_names_that_model(connect, work):
    client = connect(TENANT)
    id = start(client)
    work(lambda *_: ScriptedModel(CHECK, [answer("REVIEW_REQUIRED")]))
    done = client.get(f"{API}/investigations/{id}").json()
    assert (done["provider"], done["model_id"], done["answer"]["answered_by"]) == (
        "scripted",
        "scripted-1",
        "scripted",
    )
    assert done["usage"]["output_tokens"] == 10 and done["prompt_version"]


def test_a_failure_is_reported_without_details(connect, work):
    client = connect(TENANT)
    id = start(client)
    work(lambda *_: ScriptedModel(CHECK, RuntimeError("password=secret")))
    done = client.get(f"{API}/investigations/{id}").json()
    assert (done["state"], done["status"], done["error_code"]) == (
        "FAILED",
        "PROCESSING_ERROR",
        "INTERNAL_ERROR",
    )
    assert done["answer"] is None and len(done["trace"]) == 1 and "secret" not in str(done)
    assert client.post(f"{API}/investigations/{id}/report").status_code == 409


def test_other_tenants_and_roles(connect, work):
    owner, viewer, stranger = connect(TENANT), connect(TENANT, Role.VIEWER), connect("tn_sandbox", Role.ADMIN)
    id = start(owner)
    work()
    review = owner.post(f"{API}/investigations/{id}/review", json={}).json()["id"]
    assert viewer.get(f"{API}/investigations/{id}").status_code == 200
    assert viewer.post(f"{API}/investigations", json=QUESTION).status_code == 403
    assert viewer.post(f"{API}/investigations/{id}/review", json={}).status_code == 403
    for path in (f"investigations/{id}", f"investigations/{id}/events", f"reviews/{review}"):
        assert stranger.get(f"{API}/{path}").status_code == 404, path
    for path, body in (
        (f"investigations/{id}/review", {}),
        (f"investigations/{id}/report", None),
        (f"reviews/{review}/decisions", {"decision": "APPROVED", "reason": "Looks fine"}),
        (f"reviews/{review}/notification", {}),
    ):
        assert stranger.post(f"{API}/{path}", json=body).status_code == 404, path
    assert stranger.get(f"{API}/investigations").json()["total"] == 0
    assert stranger.get(f"{API}/reviews").json() == []


def test_a_tenant_without_documents_gets_no_invented_answer(connect, work):
    client = connect("tn_sandbox")
    id = start(client)
    work()
    done = client.get(f"{API}/investigations/{id}").json()
    assert done["status"] in ("INSUFFICIENT_EVIDENCE", "PROCESSING_ERROR")


def test_rights_are_checked_again_when_the_work_starts(connect, work, engine: Engine):
    client = connect(TENANT)
    id = start(client)
    with Session(engine) as session, session.begin():
        actor = session.get_one(m.Investigation, (TENANT, id)).actor_id
        session.execute(update(m.Membership).where(m.Membership.user_id == actor).values(status="DISABLED"))
    work()
    with Session(engine) as session:
        done = session.get_one(m.Investigation, (TENANT, id))
        assert (done.state, done.error_code) == ("FAILED", "NOT_ALLOWED")


def test_abandoned_work_is_retried_and_then_given_up(connect, work, engine: Engine):
    client = connect(TENANT)
    first, second = start(client), start(client)
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    with Session(engine) as session, session.begin():
        for id, attempts in ((first, 1), (second, MAX_ATTEMPTS)):
            i = session.get_one(m.Investigation, (TENANT, id))
            i.state, i.started_at, i.attempts = "RUNNING", long_ago, attempts
    work()
    assert client.get(f"{API}/investigations/{first}").json()["state"] == "COMPLETED"
    assert client.get(f"{API}/investigations/{second}").json()["error_code"] == "TOO_MANY_ATTEMPTS"


def test_the_queue_has_a_limit(connect, tenant, engine: Engine):
    client = connect(tenant)
    codes = [client.post(f"{API}/investigations", json=QUESTION).status_code for _ in range(21)]
    assert codes == [202] * 20 + [429]
    with Session(engine) as session, session.begin():
        waiting = m.Investigation.tenant_id == tenant
        assert session.scalar(select(func.count()).select_from(m.Investigation).where(waiting)) == 20
        session.execute(update(m.Investigation).where(waiting).values(state="FAILED"))


def test_the_provider_setting(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    names = {}
    for setting, key in (
        ("", ""),
        ("", "sk-test"),
        ("rules", "sk-test"),
        ("ollama", ""),
        ("claude-code", ""),
    ):
        monkeypatch.setenv("MODEL_PROVIDER", setting)
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)
        names[setting, bool(key)] = configured_provider("q", {}).name
    assert names == {
        ("", False): "rules",
        ("", True): "anthropic",
        ("rules", True): "rules",
        ("ollama", False): "ollama",
        ("claude-code", False): "claude-code",
    }
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    for setting, claude_key, chosen in (
        ("", "", "gemini"),
        ("", "sk-test", "anthropic"),
        ("gemini", "sk-test", "gemini"),
    ):
        monkeypatch.setenv("MODEL_PROVIDER", setting)
        monkeypatch.setenv("ANTHROPIC_API_KEY", claude_key)
        assert configured_provider("q", {}).name == chosen
    monkeypatch.setenv("GEMINI_API_KEY", " ")
    with pytest.raises(Exception, match="No Gemini key"):
        configured_provider("q", {})
    monkeypatch.setenv("MODEL_PROVIDER", "guess")
    with pytest.raises(Exception, match="MODEL_PROVIDER must be"):
        configured_provider("q", {})
