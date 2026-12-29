"""What would no longer be right if a change notice were released as written, without releasing it."""

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from fixtures.synthetic_oem import build_documents as build
from packages.contracts.enums import Role
from packages.domain import models as m
from tests.integration.helpers import API, send

pytestmark = pytest.mark.integration
MASTER, BOM = "HydraFlow part master, 2026-11", "PX-40 BOM export, 2026-11"
CATALOG = "PX-40 Parts Catalog, Revision 4"
TABLES = (m.ChangeNotice, m.Part, m.Discrepancy, m.ExtractionRun, m.DocumentVersion, m.EvidenceClaim)
LATEST = ["PX40-1700", "PX40-1810"]


def check(client, id: str):
    return client.get(f"{API}/documents/{id}/release-check")


def upload(client, work, name: str, data: bytes) -> str:
    id = send(client, name, data).json()["id"]
    work()
    return id


def draft(client, work) -> str:
    return upload(client, work, "ECN-0262.pdf", (build.DRAFTS / "ECN-0262.pdf").read_bytes())


def test_a_draft_shows_what_must_be_updated_first(connect, work, engine: Engine):
    client = connect("tn_hydraflow")
    id = draft(client, work)

    def counts() -> list[int]:
        with Session(engine) as session:
            return [session.scalar(select(func.count()).select_from(t)) for t in TABLES]

    before = counts()
    found = check(connect("tn_hydraflow", Role.VIEWER), id).json()
    assert (found["change_ref"], found["status"], found["checked_for"]) == ("ECN-0262", "DRAFT", "2027-02-01")
    assert found["ready"] is False and found["problems"] == []
    todo = {d["document"]: d["items"] for d in found["to_update"]}
    assert set(todo) == {MASTER, BOM, CATALOG}
    (master,), (bom,), (catalog,) = todo[MASTER], todo[BOM], todo[CATALOG]
    assert (master["says"], master["expected"]) == ("B is still in review", ["allow revision B"])
    # The parts list says A everywhere, the catalog B everywhere. Each is wrong for the other's machines.
    assert (bom["says"], bom["expected"], bom["machines"]) == ("fit A", ["revision B"], LATEST)
    assert (catalog["says"], catalog["expected"]) == ("fit B", ["revision A"])
    assert catalog["machine_count"] == 13 and not set(LATEST) & set(catalog["machines"])
    assert bom["evidence"][0]["row"] and found["machines"] == LATEST
    assert {x["document"] for x in found["changes"][0]["listed_in"]} == {BOM, CATALOG}
    assert counts() == before  # a dry run leaves no trace


def test_the_same_result_whether_a_draft_is_published_or_not(connect, work):
    admin = connect("tn_hydraflow", Role.ADMIN)
    id = draft(admin, work)
    before = check(admin, id).json()
    run = admin.get(f"{API}/documents/{id}").json()["latest_run"]["id"]
    body = {"run_id": run, "note": "For information"}
    assert admin.post(f"{API}/documents/{id}/publish", json=body).status_code == 200
    assert check(admin, id).json() == before
    admin.post(f"{API}/documents/{id}/withdraw", json={"note": "End of test"})


def test_a_released_notice_shows_what_still_has_to_follow(connect):
    found = check(connect("tn_hydraflow"), "dv_ecn-0241").json()
    assert {d["document"] for d in found["to_update"]} == {CATALOG, "PX-40 Service Manual, Revision 2"}
    assert all(i["expected"] == ["revision C"] for d in found["to_update"] for i in d["items"])


@pytest.fixture
def ecn(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "OUT", tmp_path)

    def make(part: str, old: str, new: str, status: str = "DRAFT", effective: str = "2027-02-01") -> bytes:
        cover = [["Field", "Value"], ["Title", "Test"], ["Product family", "PX-40 pump"], ["Status", status],
                 ["Issued date", "2026-12-28"], ["Effective date", effective]]  # fmt: skip
        header = ["Item", "Part", "Previous revision", "New revision", "Serial range"]
        item = ["1", part, old, new, "PX40-1000 onward"]
        sentence = f"{part} Revision {new} supersedes Revision {old} for machines PX40-1000 onward."
        first = [build.h1("Engineering Change Notice ECN-0900"), build._table(cover, [45, 120])]
        second = [build._table([header, item], [15, 35, 35, 35, 60]), build.h2("3. Applicability"), sentence]
        build._pdf("e.pdf", "ECN-0900", [first, second])
        return (tmp_path / "e.pdf").read_bytes()

    return make


def test_what_must_exist_first(connect, work, ecn):
    """The new revision is in no part master yet. Nothing can be calculated, but the reason is given."""
    client = connect("tn_hydraflow")
    found = check(client, upload(client, work, "a.pdf", ecn("SHFT-150", "A", "B"))).json()
    assert found["ready"] is False and found["to_update"] == []
    assert "SHFT-150 revision B, which is not in a published part master" in " ".join(found["problems"])


def test_a_change_that_all_documents_already_follow_is_ready(connect, work, ecn):
    """Also without an effective date: it is then checked for today."""
    client = connect("tn_hydraflow")
    data = ecn("GSKT-118", "P2", "A", effective="To be confirmed")
    found = check(client, upload(client, work, "b.pdf", data)).json()
    assert (found["ready"], found["to_update"], found["problems"]) == (True, [], [])
    assert found["effective_date"] is None and found["checked_for"] and len(found["machines"]) == 15


def test_what_cannot_be_checked(connect, work, ecn):
    client = connect("tn_hydraflow")
    data = ecn("SEAL-204", "B", "C", status="CANCELLED")
    refused = check(client, upload(client, work, "c.pdf", data))
    assert refused.status_code == 409 and "cancelled" in refused.json()["error"]["message"]
    assert check(client, "dv_man-r2").status_code == check(client, "dv_x").status_code == 404
    assert check(connect("tn_sandbox", Role.ADMIN), "dv_ecn-0241").status_code == 404
