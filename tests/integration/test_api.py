"""Upload to evidence through the real API, worker and database."""

from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.domain import models as m
from packages.domain.corpus import Corpus
from packages.domain.facts_loader import facts_from_records, load_facts
from tests.integration.helpers import API, DOCUMENTS, send

pytestmark = pytest.mark.integration


def test_upload_to_evidence(connect, tenant, work):
    client = connect(tenant)
    assert send(client, "part-master-2026-11.csv", issued_at="2026-11-02").status_code == 202
    response = send(client, "ECN-0241.pdf")
    assert (response.status_code, response.json()["state"]) == (202, "RECEIVED")
    url = f"{API}/documents/{response.json()['id']}"
    assert client.get(f"{url}/pages/2").status_code == 404  # not processed yet
    work()

    document = client.get(url).json()
    assert (document["type"], document["title"]) == (
        "ENGINEERING_CHANGE_NOTICE", "ECN-0241 Mechanical shaft seal revision change",
    )  # fmt: skip
    assert (document["state"], document["effective_at"]) == ("READY", "2026-11-01")
    run = document["latest_run"]
    assert [s["stage"] for s in run["stages"]] == [
        "VERIFIED",
        "PARSED",
        "CLASSIFIED",
        "EXTRACTED",
        "RECONCILED",
        "INDEXED",
    ]
    assert (run["page_count"], run["claim_count"], run["published"]) == (2, 5, False)
    assert {(r["part"], r["revision"], r["status"]) for r in run["part_references"]} == {
        ("SEAL-204", "B", "MATCHED"), ("SEAL-204", "C", "MATCHED"),
    }  # fmt: skip

    evidence = client.get(f"{url}/evidence").json()
    claim = next(e for e in evidence if e["predicate"] == "SUPERSEDES_REVISION")
    assert client.get(f"{API}/evidence/{claim['id']}").json() == claim
    page = client.get(f"{url}/pages/{claim['page']}").json()
    assert claim["quote"] in page["text"] and claim in page["evidence"] and page["has_image"]

    plain = client.get(f"{url}/pages/2/image")
    framed = client.get(f"{url}/pages/2/image", params={"evidence_id": claim["id"]})
    assert plain.headers["content-type"] == framed.headers["content-type"] == "image/png"
    before, after = pymupdf.Pixmap(plain.content), pymupdf.Pixmap(framed.content)
    x0, y0, *_ = claim["locator"]["boxes"][0]
    scale = before.width / page["width"]
    corner = int((x0 - 3) * scale) + 1, int((y0 - 2) * scale) + 1
    assert before.pixel(*corner) == (255, 255, 255) and after.pixel(*corner) == (200, 30, 30)


def test_spreadsheet_evidence_points_to_a_row(connect, tenant, work):
    client = connect(tenant)
    id = send(client, "PX40-parts-catalog-r4.xlsx").json()["id"]
    work()
    evidence = client.get(f"{API}/documents/{id}/evidence").json()
    claim = next(e for e in evidence if e["subject_key"] == "SEAL-204")
    assert claim["locator"] == {"sheet": "PX-40", "row": 6}
    page = client.get(f"{API}/documents/{id}/pages/1").json()
    assert " | ".join(dict(map(tuple, page["rows"]))[6]) == claim["quote"] and not page["has_image"]
    assert client.get(f"{API}/documents/{id}/pages/1/image").status_code == 404


def test_the_same_file_is_stored_once(connect, tenant, engine):
    client = connect(tenant)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: send(client, "ECN-0238.pdf"), range(4)))
    assert sorted(r.status_code for r in results) == [200, 200, 200, 202]
    assert len({r.json()["id"] for r in results}) == 1
    with Session(engine) as session:
        runs = select(func.count()).select_from(m.ExtractionRun).where(m.ExtractionRun.tenant_id == tenant)
        assert session.scalar(runs) == 1


def test_versions_are_filed_under_one_document(connect, tenant, work, engine):
    client = connect(tenant)
    for name in (
        "PX40-service-manual-r1.pdf",
        "PX40-service-manual-r2.pdf",
        "PX40-service-manual-r3-draft.pdf",
    ):
        send(client, name)
    work()
    items = client.get(f"{API}/documents", params={"type": "SERVICE_MANUAL"}).json()["items"]
    assert {i["version_label"] for i in items} == {"Revision 1", "Revision 2", "Revision 3 draft"}
    with Session(engine) as session:
        assert len(session.scalars(select(m.Document).where(m.Document.tenant_id == tenant)).all()) == 1


def test_changed_contents_under_the_same_version_go_to_review(connect, tenant, work):
    client = connect(tenant)
    original = (DOCUMENTS / "PX40-parts-catalog-r4.xlsx").read_bytes()
    send(client, "a.xlsx", original)
    id = send(client, "b.xlsx", original + b"\n").json()["id"]
    work()
    findings = client.get(f"{API}/documents/{id}").json()["latest_run"]["findings"]
    assert "VERSION_ALREADY_EXISTS" in {f["code"] for f in findings}


def test_a_missing_date_is_supplied_by_reprocessing(connect, tenant, work):
    client = connect(tenant)
    url = f"{API}/documents/{send(client, 'part-master-2026-11.csv').json()['id']}"
    work()
    first = client.get(url).json()
    assert first["state"] == "REVIEW_REQUIRED"
    assert "ISSUE_DATE_MISSING" in {f["code"] for f in first["latest_run"]["findings"]}

    assert client.post(f"{url}/reprocess", json={"issued_at": "2026-11-02"}).status_code == 202
    assert client.post(f"{url}/reprocess").json()["already_waiting"] is True
    assert client.post(f"{url}/reprocess", json={"issued_at": "2026-11-03"}).status_code == 409
    work()
    second = client.get(url).json()
    assert (second["state"], second["issued_at"], len(second["runs"])) == ("READY", "2026-11-02", 2)
    comparison = second["latest_run"]["comparison"]
    assert comparison["with_run"] == first["latest_run"]["id"]
    assert comparison["added"] == comparison["removed"] == comparison["changed"] == []
    old = client.get(f"{url}/evidence", params={"run_id": first["latest_run"]["id"]}).json()
    assert len(old) == 19  # the first run's claims are still there


def test_uploads_and_reprocessing_do_not_change_the_rules(connect, work, engine):
    """Published facts stay as they are, and a differing result is reported."""
    client = connect("tn_hydraflow")
    expected = facts_from_records(Corpus().records)
    for version in ("dv_ecn-0241", "dv_man-r2", "dv_cat-r4", "dv_bom-2026-11", "dv_pm-2026-11"):
        assert client.post(f"{API}/documents/{version}/reprocess").status_code == 202
    text = (DOCUMENTS / "PX40-bom-2026-11.csv").read_text().replace("SEAL-204,C", "SEAL-204,D")
    new = send(client, "PX40-bom-2026-12.csv", text.encode(), issued_at="2026-12-20").json()["id"]
    work()
    for version in ("dv_ecn-0241", "dv_man-r2", "dv_cat-r4", "dv_bom-2026-11", "dv_pm-2026-11"):
        run = client.get(f"{API}/documents/{version}").json()["latest_run"]
        assert run["comparison"]["with_published"] is True
        assert "DIFFERS_FROM_PUBLISHED" not in {f["code"] for f in run["findings"]}, version
    run = client.get(f"{API}/documents/{new}").json()["latest_run"]
    assert {"part": "SEAL-204", "revision": "D", "status": "UNKNOWN_REVISION", "claims": 1} in run[
        "part_references"
    ]
    assert run["state"] == "REVIEW_REQUIRED"
    with Session(engine) as session:
        assert load_facts(session, "tn_hydraflow") == expected


def test_a_result_that_differs_from_published_claims_goes_to_review(connect, work, engine):
    with Session(engine) as session, session.begin():
        claim = session.get_one(m.EvidenceClaim, ("tn_hydraflow", "ev_ecn-0238_effective"))
        claim.object = {"effective_date": "2026-04-02"}
    client = connect("tn_hydraflow")
    client.post(f"{API}/documents/dv_ecn-0238/reprocess")
    work()
    run = client.get(f"{API}/documents/dv_ecn-0238").json()["latest_run"]
    assert run["state"] == "REVIEW_REQUIRED"
    assert run["comparison"]["changed"] == [
        {
            "claim": "ECN-0238 / EFFECTIVE_FROM",
            "before": {"effective_date": "2026-04-02"},
            "after": {"effective_date": "2026-04-01"},
        }
    ]
    with Session(engine) as session, session.begin():
        claim = session.get_one(m.EvidenceClaim, ("tn_hydraflow", "ev_ecn-0238_effective"))
        claim.object = {"effective_date": "2026-04-01"}
