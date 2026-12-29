"""Search finds the right passages, only in published documents and only in the caller's tenant."""

from datetime import date

import pytest
from sqlalchemy import Engine

from packages.config import model_dir
from packages.contracts.enums import DocumentType, Role
from packages.contracts.evaluation import GoldSet
from packages.domain.db import tenant_session
from packages.evaluation.retrieval import found
from packages.ingestion.storage import Storage
from packages.retrieval.embedding import LocalEmbedder
from packages.retrieval.index import reindex
from packages.retrieval.search import ALL_CHANNELS, SearchResult, search
from tests.integration.helpers import API, DOCUMENTS, FakeEmbedder, send

pytestmark = pytest.mark.integration
DAY = date(2026, 12, 15)


@pytest.fixture(scope="module", autouse=True)
def indexed(engine: Engine, storage: Storage) -> None:
    assert reindex(engine, storage, FakeEmbedder()) == 11


@pytest.fixture
def ask(engine: Engine):
    def run(query: str, day: date = DAY, embedder=None, **options) -> SearchResult:
        with tenant_session(engine, "tn_hydraflow") as session:
            return search(session, "tn_hydraflow", query, day, embedder or FakeEmbedder(), **options)

    return run


def test_an_exact_part_and_revision_comes_first(ask):
    hits = ask("seal-204 revision c", top_k=10).hits
    assert "SEAL-204 REVISION C" in hits[0].matched_identifiers
    exact = ["SEAL-204 REVISION C" in h.matched_identifiers for h in hits]
    assert exact == sorted(exact, reverse=True)


def test_a_hit_carries_everything_needed_to_cite_it(ask):
    hit = ask("Install SEAL-204 Revision B carbon face", document_types=[DocumentType.SERVICE_MANUAL]).hits[0]
    assert (hit.title, hit.version_label, hit.standing, hit.page) == (
        "PX-40 Service Manual", "Revision 2", "CURRENT", 4,
    )  # fmt: skip
    assert "Install SEAL-204 Revision B" in hit.quote and hit.locator["boxes"]
    assert "ev_man-r2_SP-04_s3" in hit.evidence_ids


def test_older_versions_and_drafts_rank_below_and_say_so(ask):
    options = {"document_types": [DocumentType.SERVICE_MANUAL], "top_k": 20}
    hits = ask("replacing the shaft seal", **options).hits
    standing = {h.version_label: h.standing for h in hits}
    assert standing["Revision 2"] == "CURRENT" and "draft" in standing["Revision 3 draft"]
    assert "replaced" in standing["Revision 1"] and hits[0].version_label == "Revision 2"
    assert ask("replacing the shaft seal", date(2025, 6, 1), **options).hits[0].version_label == "Revision 1"
    assert ask("shaft seal in Revision 1", **options).hits[0].version_label == "Revision 1"


def test_a_year_in_the_question_does_not_name_a_version(ask):
    hits = ask("SEAL-204 in 2026", document_types=[DocumentType.BOM_EXPORT]).hits
    assert hits[0].version_label == "2026-11"


def test_filters(ask):
    hits = ask("casing", part_number="scr-825", top_k=20).hits
    assert hits and all("SCR-825" in h.quote for h in hits)
    kinds = {h.document_type for h in ask("SEAL-204", document_types=[DocumentType.PART_MASTER]).hits}
    assert kinds == {"PART_MASTER"}


@pytest.mark.parametrize(
    "query", ["'; DROP TABLE parts; --", "a & | ! ( ) :*", "the of and", "%_\\", "SEAL-204" * 500]
)
def test_odd_queries_are_harmless(ask, query):
    ask(query)


def test_results_do_not_change_between_calls(ask):
    first, second = (ask("SEAL-204", top_k=20).hits for _ in range(2))
    assert [h.passage_id for h in first] == [h.passage_id for h in second]


def test_without_the_model_words_still_work(ask):
    class Broken(FakeEmbedder):
        def query(self, text):
            raise OSError("no model")

    result = ask("SEAL-204 Revision B", embedder=Broken())
    assert result.hits and result.warnings


def test_only_published_documents_of_the_own_tenant_are_found(connect, tenant, work):
    client, other = connect(tenant, Role.ADMIN), connect("tn_sandbox")
    id = send(client, "part-master-2026-11.csv", issued_at="2026-11-02").json()["id"]
    work()

    def passages(who) -> list[dict]:
        response = who.get(f"{API}/search", params={"q": "SEAL-204", "as_of": "2026-12-15"})
        assert response.status_code == 200
        return response.json()["passages"]

    assert passages(client) == []
    run_id = client.get(f"{API}/documents/{id}").json()["latest_run"]["id"]
    assert client.post(f"{API}/documents/{id}/publish", json={"run_id": run_id}).status_code == 200
    assert {p["document_id"] for p in passages(client)} == {id}
    evidence = client.get(f"{API}/evidence/{passages(client)[0]['evidence_ids'][0]}").json()
    assert evidence["document_id"] == id
    assert passages(other) == []
    client.post(f"{API}/documents/{id}/withdraw", json={"note": "No longer valid"})
    assert passages(client) == []


def test_indexing_without_a_model_is_reported(connect, tenant, engine, storage):
    from apps.worker.main import run_once

    client = connect(tenant)
    id = send(client, "ECN-0241.pdf", (DOCUMENTS / "ECN-0241.pdf").read_bytes()).json()["id"]
    while run_once(engine, storage, None):
        pass
    findings = client.get(f"{API}/documents/{id}").json()["latest_run"]["findings"]
    assert "INDEXED_WITHOUT_MODEL" in {f["code"] for f in findings}


@pytest.mark.model
def test_recall_meets_the_target(engine: Engine, storage: Storage, gold: GoldSet):
    """The project report asks for Recall@5 of at least 0.90."""
    if not any(model_dir().glob("models--*")):
        pytest.skip("the embedding model has not been downloaded")
    embedder = LocalEmbedder(model_dir())
    reindex(engine, storage, embedder)
    cases = [c for c in gold.cases if c.gold_evidence_ids]
    with tenant_session(engine, "tn_hydraflow") as session:
        hits = [bool(found(session, embedder, c, ALL_CHANNELS, 5)) for c in cases]
    assert sum(hits) / len(hits) >= 0.90


@pytest.mark.parametrize("id", ["ev_man-r2_SP-04_s3", "ev_cat-r4_SEAL-204", "passage"])
def test_any_cited_evidence_opens_in_its_place(connect, ask, id):
    """Seeded claims, spreadsheet rows and passages without a claim can all be cited in an answer."""
    client = connect("tn_hydraflow", Role.VIEWER)
    if id == "passage":
        hits = ask("every 2000 operating hours", document_types=[DocumentType.SERVICE_MANUAL]).hits
        id = next(h.passage_id for h in hits if "2000" in h.quote)
    context = client.get(f"{API}/evidence/{id}/context").json()
    image = client.get(f"{API}/evidence/{id}/image")
    if context["row"]:
        cited = dict(map(tuple, context["rows"]))[context["row"]]
        assert " | ".join(cited) == context["quote"] and image.status_code == 404
    else:
        plain = client.get(f"{API}/documents/{context['document_id']}/pages/{context['page']}/image")
        assert context["has_image"] and image.status_code == 200 and image.content != plain.content
    assert connect("tn_sandbox").get(f"{API}/evidence/{id}/context").status_code == 404
