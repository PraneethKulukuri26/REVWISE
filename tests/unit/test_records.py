"""Records built from claims must equal the hand-written ones, and contradictions must stop the build."""

from collections.abc import Callable
from datetime import date

import pytest

from packages.domain import models as m
from packages.domain.corpus import Corpus
from packages.domain.records import RECORD_MODELS, Problems, RecordBuilder


def values(records) -> dict[str, dict]:
    return {
        f"{r.__tablename__}/{r.id}": {c.key: getattr(r, c.key) for c in r.__table__.columns} for r in records
    }


def build(corpus: Corpus, claims: list[m.EvidenceClaim] | None = None):
    claims = list(corpus.claims.values()) if claims is None else claims
    return RecordBuilder(
        corpus.tenant_id,
        corpus.of(m.ProductFamily),
        corpus.of(m.Document),
        corpus.of(m.DocumentVersion),
        [(corpus.pages[c.page_id].document_version_id, c) for c in claims],
    ).build()


def test_records_built_from_claims_equal_the_hand_written_records(corpus: Corpus):
    assert values(build(corpus)) == values(r for r in corpus.records if isinstance(r, RECORD_MODELS))


def changed(corpus: Corpus, claim_id: str, **new) -> list[m.EvidenceClaim]:
    copies = []
    for c in corpus.claims.values():
        fields = {k.key: getattr(c, k.key) for k in c.__table__.columns}
        if c.id == claim_id:
            fields["object"] = c.object | new
        copies.append(m.EvidenceClaim(**fields))
    return copies


def without(prefix: str) -> Callable[[Corpus], list[m.EvidenceClaim]]:
    return lambda corpus: [c for c in corpus.claims.values() if not c.id.startswith(prefix)]


@pytest.mark.parametrize(
    ("claims", "message"),
    [
        (without("ev_pm-2026-11_SEAL-204_C"), "SEAL-204 revision C, which is not in a published part master"),
        (without("ev_pm-2026-11_ORG-052"), "names part ORG-052"),
        (lambda c: changed(c, "ev_bom-2026-11_SEAL-204", serial_from="PX41-1600"), "family of PX40-bom"),
        (lambda c: changed(c, "ev_ecn-0241_supersession", serial_from="PX40-16"), "not a valid PX-40 serial"),
        (lambda c: changed(c, "ev_bom-2026-11_SEAL-204", child_revision="D"), "SEAL-204 revision D"),
        (lambda c: changed(c, "ev_cat-r4_SEAL-204", revision="D"), "SEAL-204 revision D"),
        (lambda c: changed(c, "ev_reg_PX40-1642", product_family="PX-55"), "PX-55 is not configured"),
        (lambda c: changed(c, "ev_pm-2026-11_SEAL-204_C", supersedes_revision="C"), "replace itself"),
        (lambda c: changed(c, "ev_man-r2_SP-04_s2", step_no=1), "two versions of SP-04 step 1"),
    ],
)
def test_what_does_not_fit_together_is_refused(corpus: Corpus, claims, message):
    with pytest.raises(Problems) as error:
        build(corpus, claims(corpus))
    assert any(message in p for p in error.value.messages), error.value.messages


def test_a_notice_that_contradicts_itself_is_refused(corpus: Corpus):
    original = corpus.claims["ev_ecn-0241_supersession"]
    fields = {k.key: getattr(original, k.key) for k in original.__table__.columns}
    second = m.EvidenceClaim(
        **fields | {"id": "ev_x", "object": original.object | {"serial_from": "PX40-1700"}}
    )
    with pytest.raises(Problems, match="ECN-0241 contradicts itself about SEAL-204"):
        build(corpus, [*corpus.claims.values(), second])


def test_the_latest_part_master_wins_and_older_revisions_are_kept(corpus: Corpus):
    version = m.DocumentVersion(tenant_id=corpus.tenant_id, id="dv_new", document_id="doc_part-master",
                                filename="new.csv", issued_at=date(2027, 1, 1))  # fmt: skip
    row = {
        "revision": "B",
        "lifecycle_status": "OBSOLETE",
        "valid_to": "2027-01-01",
        "supersedes_revision": "A",
    }
    claim = m.EvidenceClaim(tenant_id=corpus.tenant_id, id="ev_new", page_id="pg_new", subject_type="PART",
                            subject_key="SEAL-204", predicate="HAS_REVISION", object=row)  # fmt: skip
    builder = RecordBuilder(
        corpus.tenant_id, corpus.of(m.ProductFamily), corpus.of(m.Document),
        [version, *corpus.of(m.DocumentVersion)],
        [("dv_new", claim)]
        + [(corpus.pages[c.page_id].document_version_id, c) for c in corpus.claims.values()],
    )  # fmt: skip
    records = {r.id: r for r in builder.build()}
    assert records["rev_SEAL-204_B"].lifecycle_status == "OBSOLETE"
    assert records["rev_SEAL-204_B"].evidence_id == "ev_new"
    assert records["rev_SEAL-204_C"].evidence_id == "ev_pm-2026-11_SEAL-204_C"
    assert "sup_SEAL-204_B_ev_pm-2026-11_SEAL-204_B" not in records
