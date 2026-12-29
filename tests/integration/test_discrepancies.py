"""The list of disagreements keeps itself up to date, and people plan who corrects what."""

from datetime import date

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from apps.worker import main as worker
from fixtures.synthetic_oem import build_documents as build
from packages.contracts.enums import Role
from packages.domain import models as m
from packages.domain.discrepancies import check_documents, disagreements
from tests.integration.helpers import API, send

pytestmark = pytest.mark.integration
TENANT, URL = "tn_hydraflow", f"{API}/discrepancies"
MANUAL, CATALOG = "PX40-service-manual-r3.pdf", "PX40-parts-catalog-r5.xlsx"


def listed(client, **params) -> dict[tuple[str, str], dict]:
    return {(d["part_number"], d["attribute"]): d for d in client.get(URL, params=params).json()}


def publish(client, work, name: str) -> str:
    id = send(client, name, (build.CORRECTED / name).read_bytes()).json()["id"]
    work()
    run = client.get(f"{API}/documents/{id}").json()["latest_run"]["id"]
    assert client.post(f"{API}/documents/{id}/publish", json={"run_id": run}).status_code == 200
    return id


def test_every_deliberate_disagreement_is_listed_without_a_question(connect):
    found = listed(connect(TENANT, Role.VIEWER))
    first = {key: {s["document"] for s in d["sides"] if s["differs"]} for key, d in found.items()}
    manual, catalog, bom = (
        "PX-40 Service Manual, Revision 2",
        "PX-40 Parts Catalog, Revision 4",
        "PX-40 BOM export, 2026-11",
    )
    assert first == {
        ("SEAL-204", "REVISION"): {manual, catalog},
        ("SCR-825", "QUANTITY"): {manual},
        ("FLT-090", "REVISION"): {catalog},
        ("COUP-115", "REVISION"): {bom, catalog},
        ("ORG-052", "SERIAL_RANGE"): {manual},
        ("IMP-310", "REVISION"): {manual, catalog, bom},
    }
    seal = found["SEAL-204", "REVISION"]
    assert seal["machines"] == ["PX40-1600", "PX40-1601", "PX40-1642", "PX40-1700", "PX40-1810"]
    (side,) = [s for s in seal["sides"] if s["document"] == manual]
    assert {(p["procedure"], p["step"], p["page"]) for p in side["places"] if p["step"]} == {("SP-04", 3, 4)}
    assert found["IMP-310", "REVISION"]["machine_count"] == len(found["IMP-310", "REVISION"]["machines"]) == 1


def test_an_entry_keeps_its_plan_until_the_documents_agree(connect, work, engine: Engine):
    admin, key = connect(TENANT, Role.ADMIN), ("SEAL-204", "REVISION")
    before = listed(admin)[key]
    plan = {"mine": True, "due_on": "2027-01-15", "note": " Correct step 3 "}
    planned = admin.post(f"{URL}/{before['id']}", json=plan).json()
    me = admin.get(f"{API}/me").json()["id"]
    assert (planned["owner_id"], planned["due_on"], planned["note"]) == (me, "2027-01-15", "Correct step 3")
    assert planned["owner"] and planned["first_seen_at"] == before["first_seen_at"]

    publish(admin, work, MANUAL)
    now = listed(admin)
    assert ("SCR-825", "QUANTITY") not in now and ("ORG-052", "SERIAL_RANGE") not in now
    half = now[key]  # the catalog still says B, so it is the same entry with the same plan
    assert (half["id"], half["owner_id"], half["note"]) == (before["id"], me, "Correct step 3")
    assert {s["document"] for s in half["sides"] if s["differs"]} == {"PX-40 Parts Catalog, Revision 4"}

    catalog = publish(admin, work, CATALOG)
    assert key not in listed(admin)
    settled = listed(admin, resolved=True)[key]
    assert settled["id"] == before["id"] and settled["resolved_at"] and settled["owner_id"] == me
    assert (
        admin.post(f"{URL}/{before['id']}", json={"note": "x"}).json()["error"]["code"] == "ALREADY_SETTLED"
    )

    admin.post(f"{API}/documents/{catalog}/withdraw", json={"note": "Issued too early"})
    again = listed(admin)[key]  # a new entry, because it is a new problem
    assert again["id"] != before["id"] and again["owner_id"] is None
    with Session(engine) as session:
        events = session.scalars(select(m.AuditEvent).where(m.AuditEvent.subject_id == before["id"])).all()
    assert [e.action for e in events] == ["discrepancy.planned"] and events[0].detail[
        "due_on"
    ] == "2027-01-15"


def test_only_what_is_given_changes_and_nothing_is_recorded_twice(connect, engine: Engine):
    client = connect(TENANT)
    id = listed(client)["FLT-090", "REVISION"]["id"]
    client.post(f"{URL}/{id}", json={"mine": True, "due_on": "2027-02-01", "note": "Ask engineering"})
    client.post(f"{URL}/{id}", json={"mine": True})
    left = client.post(f"{URL}/{id}", json={"due_on": None, "note": ""}).json()
    assert (left["owner_id"] is not None, left["due_on"], left["note"]) == (True, None, None)
    assert client.post(f"{URL}/{id}", json={"mine": False}).json()["owner_id"] is None
    with Session(engine) as session:
        events = session.scalars(select(m.AuditEvent.id).where(m.AuditEvent.subject_id == id)).all()
    assert len(events) == 3


def test_who_may_see_and_plan(connect):
    viewer, stranger = connect(TENANT, Role.VIEWER), connect("tn_sandbox", Role.ADMIN)
    id = listed(viewer)["COUP-115", "REVISION"]["id"]
    assert viewer.post(f"{URL}/{id}", json={"mine": True}).status_code == 403
    assert viewer.post(f"{URL}/check").status_code == 403
    assert (
        stranger.get(URL).json() == []
        and stranger.post(f"{URL}/{id}", json={"mine": True}).status_code == 404
    )
    assert stranger.post(f"{URL}/check").json() == {"opened": 0, "closed": 0, "open": 0}
    assert connect(TENANT).post(f"{URL}/{id}", json={"resolved": True}).status_code == 422  # not by hand


def test_a_notice_that_takes_effect_overnight_is_noticed(engine: Engine):
    """Nobody publishes anything on 1 November, but ECN-0241 comes into force."""
    seal = ("PX-40", "SEAL-204", "REVISION")
    with Session(engine) as session:
        eve, day = (disagreements(session, TENANT, d) for d in (date(2026, 10, 31), date(2026, 11, 1)))
        assert seal not in eve and seal in day
        check_documents(session, TENANT, date(2026, 10, 31))
        assert check_documents(session, TENANT, date(2026, 11, 1)).opened >= 1
        assert check_documents(session, TENANT, date(2026, 11, 1)).opened == 0
        session.rollback()


def test_the_worker_checks_once_a_day_and_one_failure_stops_nothing(engine: Engine, monkeypatch):
    calls = []

    def check(session, tenant_id):
        calls.append(tenant_id)
        if tenant_id == TENANT:
            raise ValueError("unreadable data")
        return check_documents(session, tenant_id)

    monkeypatch.setattr(worker, "check_documents", check)
    done: dict[str, date] = {}
    worker.check_all_documents(engine, done)
    worker.check_all_documents(engine, done)
    assert len(calls) == len(set(calls)) and {TENANT, "tn_sandbox"} <= set(calls)
    done["tn_sandbox"] = date(2026, 1, 1)
    worker.check_all_documents(engine, done)
    assert calls[-1] == "tn_sandbox"
