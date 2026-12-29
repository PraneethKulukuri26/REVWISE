"""Publishing decides what the rules use. It must be complete, reversible and refuse what does not fit."""

import dataclasses
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from fixtures.synthetic_oem import build_documents as build
from packages.contracts.enums import AnswerStatus, Role
from packages.domain import models as m
from packages.domain.corpus import Corpus
from packages.domain.facts_loader import facts_from_records, load_facts
from packages.ingestion.publishing import conflicts_on
from packages.rules.assessment import assess_revision
from tests.integration.helpers import API, send

pytestmark = pytest.mark.integration
DAY = date(2026, 12, 29)
# File name and what its uploader has to add. The part master comes first because the others refer to it.
FILES = [
    ("part-master-2026-11.csv", {"issued_at": "2026-11-02"}),
    ("PX40-bom-2026-09.csv", {"issued_at": "2026-09-30"}),
    ("PX40-bom-2026-11.csv", {"issued_at": "2026-11-30"}),
    ("PX40-machine-register.csv", {"issued_at": "2026-12-01", "version_label": "2026-12"}),
    ("PX40-parts-catalog-r3.xlsx", {}),
    ("PX40-parts-catalog-r4.xlsx", {}),
    ("ECN-0238.pdf", {}),
    ("ECN-0241.pdf", {}),
    ("PX40-service-manual-r1.pdf", {}),
    ("PX40-service-manual-r2.pdf", {}),
    ("PX40-service-manual-r3-draft.pdf", {}),
]
KNOWN_CONFLICTS = {
    "SEAL-204 REVISION", "SCR-825 QUANTITY", "FLT-090 REVISION", "COUP-115 REVISION", "ORG-052 SERIAL_RANGE",
    "IMP-310 REVISION",
}  # fmt: skip


def publish(client, id: str, note: str | None = None, run_id: str | None = None):
    run_id = run_id or client.get(f"{API}/documents/{id}").json()["latest_run"]["id"]
    return client.post(f"{API}/documents/{id}/publish", json={"run_id": run_id, "note": note})


def canonical(value, ids: dict[str, str]):
    """Facts with ids replaced and in a fixed order. Titles are left out: CSV files do not state one."""
    if dataclasses.is_dataclass(value):
        fields = [(f.name, getattr(value, f.name)) for f in dataclasses.fields(value) if f.name != "title"]
        return type(value).__name__, tuple((name, canonical(v, ids)) for name, v in fields)
    if isinstance(value, dict):
        return tuple(sorted((repr(k), canonical(v, ids)) for k, v in value.items()))
    if isinstance(value, tuple | list | frozenset):
        return tuple(sorted((canonical(v, ids) for v in value), key=repr))
    return ids.get(value, value) if isinstance(value, str) else value


def test_uploading_and_publishing_everything_gives_the_hand_written_facts(
    connect, tenant, work, engine: Engine
):
    """Starting from an empty tenant, the rules end up with exactly the same inputs as the seeded one."""
    client = connect(tenant, Role.ADMIN)
    uploaded = {name: send(client, name, **details).json()["id"] for name, details in FILES}
    work()
    for name, id in uploaded.items():
        response = publish(client, id)
        assert response.status_code == 200, (name, response.json())
    corpus = Corpus()
    with Session(engine) as session:
        facts = load_facts(session, tenant)
        assert conflicts_on(session, tenant, DAY) == KNOWN_CONFLICTS

        def key(claim, page_number, filename):
            return (
                filename,
                page_number,
                claim.subject_key,
                claim.predicate,
                repr(sorted(claim.object.items())),
            )

        files = {v.id: v.filename for v in corpus.of(m.DocumentVersion)}
        by_hand = {
            key(c, corpus.pages[c.page_id].number, files[corpus.pages[c.page_id].document_version_id]): c.id
            for c in corpus.claims.values()
        }
        rows = session.execute(
            select(m.EvidenceClaim, m.DocumentPage.number, m.DocumentVersion)
            .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
            .join(m.DocumentVersion, m.DocumentVersion.id == m.DocumentPage.document_version_id)
            .where(m.EvidenceClaim.tenant_id == tenant, m.DocumentPage.tenant_id == tenant)
            .where(m.DocumentVersion.tenant_id == tenant)
        ).all()
        seeded = {v.filename: v for v in corpus.of(m.DocumentVersion)}
        ids = {c.id: by_hand[key(c, number, v.filename)] for c, number, v in rows}
        ids |= {v.id: seeded[v.filename].id for _, _, v in rows}
        ids |= {v.document_id: seeded[v.filename].document_id for _, _, v in rows}
    assert len(rows) == 136
    # A file cannot know that a later one replaced it. The rules go by the dates, not by this label.
    for version in corpus.of(m.DocumentVersion):
        if version.id in ("dv_cat-r3", "dv_bom-2026-09"):
            version.status = "RELEASED"
    assert canonical(facts, ids) == canonical(facts_from_records(corpus.records), {})


MANUAL, CATALOG = "PX40-service-manual-r3.pdf", "PX40-parts-catalog-r5.xlsx"


def test_corrected_documents_resolve_the_demo_conflict(connect, work, engine: Engine):
    client = connect("tn_hydraflow", Role.ADMIN)

    def seal(serial: str, day: date = DAY):
        with Session(engine) as session:
            return assess_revision(load_facts(session, "tn_hydraflow"), "PX-40", "SEAL-204", serial, day)

    files = {name: (build.CORRECTED / name).read_bytes() for name in (MANUAL, CATALOG)}
    ids = {name: send(client, name, data).json()["id"] for name, data in files.items()}
    work()
    assert seal("PX40-1642").status is AnswerStatus.REVIEW_REQUIRED  # uploading alone changes nothing

    first = publish(client, ids[MANUAL]).json()
    assert first["conflicts_resolved"] == [
        "ORG-052 SERIAL_RANGE",
        "SCR-825 QUANTITY",
    ]  # the catalog still says B
    assert seal("PX40-1642").status is AnswerStatus.REVIEW_REQUIRED
    second = publish(client, ids[CATALOG]).json()
    assert "SEAL-204 REVISION" in second["conflicts_resolved"]
    assert (seal("PX40-1642").status, seal("PX40-1642").revision) == (AnswerStatus.CONFIRMED, "C")
    assert (seal("PX40-1500").status, seal("PX40-1500").revision) == (AnswerStatus.CONFIRMED, "B")
    # The old documents still answer for the time when they were current.
    assert seal("PX40-1642", date(2026, 12, 15)).status is AnswerStatus.REVIEW_REQUIRED

    withdrawn = client.post(f"{API}/documents/{ids[CATALOG]}/withdraw", json={"note": "Issued too early"})
    assert "SEAL-204 REVISION" in withdrawn.json()["conflicts_added"]
    assert seal("PX40-1642").status is AnswerStatus.REVIEW_REQUIRED
    history = client.get(f"{API}/documents/{ids[CATALOG]}/history").json()
    assert [h["action"] for h in history] == ["document.uploaded", "document.published", "document.withdrawn"]
    assert history[2]["detail"]["note"] == "Issued too early" and history[1]["actor_id"].startswith("usr_")
    assert client.get(f"{API}/documents/{ids[CATALOG]}/evidence").json()  # nothing was deleted
    client.post(f"{API}/documents/{ids[MANUAL]}/withdraw", json={"note": "End of test"})


def test_republishing_a_seeded_document_changes_nothing(connect, work, engine: Engine):
    client = connect("tn_hydraflow", Role.ADMIN)
    with Session(engine) as session:
        before = conflicts_on(session, "tn_hydraflow", DAY)
    client.post(f"{API}/documents/dv_ecn-0241/reprocess")
    work()
    result = publish(client, "dv_ecn-0241").json()
    assert result == {"published": True, "conflicts_added": [], "conflicts_resolved": []}
    with Session(engine) as session:
        assert conflicts_on(session, "tn_hydraflow", DAY) == before


def test_a_document_that_does_not_fit_is_refused_and_nothing_changes(connect, tenant, work, engine: Engine):
    client = connect(tenant, Role.ADMIN)
    bom = send(client, "PX40-bom-2026-11.csv", issued_at="2026-11-30").json()["id"]
    work()
    refused = publish(client, bom, "Parts will follow").json()["error"]
    assert refused["code"] == "DOES_NOT_FIT"
    assert any(
        "SEAL-204 revision C, which is not in a published part master" in p for p in refused["problems"]
    )
    assert client.get(f"{API}/documents/{bom}").json()["latest_run"]["published"] is False
    assert client.get(f"{API}/documents/{bom}/history").json()[1:] == []  # nothing but the upload

    master = send(client, "part-master-2026-11.csv", issued_at="2026-11-02").json()["id"]
    work()
    assert publish(client, master).status_code == 200
    assert publish(client, bom, "The part master is now published").status_code == 200
    needed = client.post(f"{API}/documents/{master}/withdraw", json={"note": "Not needed"})
    assert (needed.status_code, needed.json()["error"]["code"]) == (409, "DOES_NOT_FIT")
    with Session(engine) as session:
        assert len(load_facts(session, tenant).parts) == 13


def test_what_must_be_settled_before_publishing(connect, tenant, work, tmp_path, monkeypatch):
    client = connect(tenant, Role.ADMIN)

    def code(*args, **kwargs) -> str:
        response = publish(client, *args, **kwargs)
        assert response.status_code == 409, response.json()
        return response.json()["error"]["code"]

    master = send(client, "part-master-2026-11.csv").json()["id"]
    assert code(master) == "NOT_READ"
    work()
    first = client.get(f"{API}/documents/{master}").json()["latest_run"]["id"]
    assert code(master) == "NOTE_REQUIRED"
    assert code(master, "The date does not matter") == "DETAILS_MISSING"
    client.post(f"{API}/documents/{master}/reprocess", json={"issued_at": "2026-11-02"})
    work()
    assert code(master, run_id=first) == "NOT_THE_LATEST"
    assert publish(client, master).status_code == 200
    assert code(master) == "ALREADY_PUBLISHED"

    other = (build.OUT / "part-master-2026-11.csv").read_bytes() + b"\n"
    twin = send(client, "part-master-2026-10.csv", other, issued_at="2026-11-02").json()["id"]
    unknown = send(client, "notes.csv", b"name,amount\nfoo,1\n").json()["id"]
    monkeypatch.setattr(build, "OUT", tmp_path)
    cover = [["Field", "Value"], ["Product family", "PX-40 pump"], ["Status", "APPROVED"],
             ["Issued date", "2026-01-10"], ["Effective date", "2026-02-01"]]  # fmt: skip
    items = [["Part", "Previous revision", "New revision", "Serial range"],
             ["SEAL-204", "B", "C", "PX40-1600 onward"]]  # fmt: skip
    text = "SEAL-204 Revision C supersedes Revision B for machines PX40-1700 onward."
    build._pdf("e.pdf", "t", [[build.h1("Engineering Change Notice ECN-0900"),
                               build._table(cover, [45, 120])],
                              [build._table(items, [40, 40, 40, 50]),
                               build.h2("3. Applicability"), text]])  # fmt: skip
    torn = send(client, "e.pdf", (tmp_path / "e.pdf").read_bytes()).json()["id"]
    work()
    assert code(twin) == "SAME_ISSUE_DATE"
    assert code(unknown, "Looks fine to me") == "MUST_BE_FIXED"
    assert code(torn, "Looks fine to me") == "MUST_BE_FIXED"


def test_only_an_administrator_of_the_tenant_can_publish(connect, tenant, work):
    engineer, stranger = connect(tenant), connect("tn_sandbox", Role.ADMIN)
    id = send(engineer, "part-master-2026-11.csv", issued_at="2026-11-02").json()["id"]
    work()
    assert publish(engineer, id).status_code == 403
    assert engineer.post(f"{API}/documents/{id}/withdraw", json={"note": "Not allowed"}).status_code == 403
    assert publish(stranger, id, run_id="x").status_code == 404
    assert stranger.get(f"{API}/documents/{id}/history").status_code == 404


def test_two_people_publishing_at_once_both_succeed(connect, tenant, work, engine: Engine):
    client = connect(tenant, Role.ADMIN)
    ids = [send(client, name, **details).json()["id"] for name, details in FILES if name[0] in "pE"]
    work()
    assert publish(client, ids[0]).status_code == 200
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda id: publish(client, id), ids[1:]))
    assert [r.status_code for r in results] == [200, 200]
    with Session(engine) as session:
        assert load_facts(session, tenant).notices.keys() == {"ECN-0238", "ECN-0241"}


def test_a_tenant_without_a_policy_cannot_publish(connect, tenant, work, engine: Engine):
    with Session(engine) as session, session.begin():
        session.get_one(m.Tenant, tenant).config = {}
    client = connect(tenant, Role.ADMIN)
    id = send(client, "part-master-2026-11.csv", issued_at="2026-11-02").json()["id"]
    work()
    assert publish(client, id).json()["error"]["code"] == "TENANT_NOT_SET_UP"
