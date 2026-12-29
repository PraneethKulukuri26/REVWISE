"""Check the hand-written gold labels against the corpus, independently of any future rule engine."""

import re
from datetime import date

from packages.contracts.enums import AnswerStatus, Applicability
from packages.contracts.evaluation import HOLDOUT_PATH, GoldSet, load_gold_set
from packages.domain import models as m
from packages.domain.corpus import Corpus


def test_gold_set_targets_this_corpus(gold: GoldSet, corpus: Corpus):
    assert gold.corpus_version == corpus.version
    assert len(gold.cases) == 50


def test_gold_evidence_exists(gold: GoldSet, corpus: Corpus):
    assert {(c.id, e) for c in gold.cases for e in c.gold_evidence_ids if e not in corpus.claims} == set()


def _expected(corpus: Corpus, ref: str, family: str | None, serial: str | None, on: date) -> Applicability:
    """A deliberately plain reading of the notice, used only to audit the labels."""
    match = re.fullmatch(corpus.family["serial_pattern"], serial or "")
    if family != corpus.family["code"] or not match:
        return Applicability.UNKNOWN
    number = int(match[1])
    notice = next(n for n in corpus.of(m.ChangeNotice) if n.change_ref == ref)
    item = next(i for i in corpus.of(m.ChangeNoticeItem) if i.change_notice_id == notice.id)
    serials = next(r for r in corpus.of(m.SerialRange) if r.id == item.serial_range_id)

    def n(value: str) -> int:
        return int(value.split("-")[1])

    affected = (
        on >= notice.effective_date
        and number >= n(serials.start_value)
        and (serials.end_value is None or number <= n(serials.end_value))
        and not any(n(first) <= number <= n(last) for first, last in serials.exclusions)
    )
    return Applicability.APPLICABLE if affected else Applicability.NOT_APPLICABLE


def test_rule_labels_match_the_notices(gold: GoldSet, corpus: Corpus):
    checked = [c for c in gold.cases if c.expected_rule]
    wrong = {
        c.id: actual
        for c in checked
        if (
            actual := _expected(
                corpus,
                c.expected_rule.change_ref,
                c.context.product_family,
                c.context.machine_serial,
                c.as_of_date,
            )
        )
        != c.expected_rule.result
    }
    assert wrong == {}
    assert len(checked) == 18


def test_extraction_facts_are_stated_in_the_cited_evidence(gold: GoldSet, corpus: Corpus):
    for case in (c for c in gold.cases if c.family == "EXTRACTION"):
        stated = {k: v for e in case.gold_evidence_ids for k, v in corpus.claims[e].object.items()}
        assert case.expected_facts.items() <= stated.items(), case.id


def test_supersession_labels_match_the_links(gold: GoldSet, corpus: Corpus):
    links = {
        (s.new_revision_id.removeprefix("rev_"), s.previous_revision_id.rsplit("_", 1)[1])
        for s in corpus.of(m.PartRevisionSupersession)
    }
    facts = {c.id: c.expected_facts for c in gold.cases}
    assert ("SEAL-204_C", facts["SUP-01"]["previous_revision"]) in links
    assert (f"SEAL-204_{facts['SUP-02']['revision']}", "A") in links
    chain = facts["SUP-03"]["chain"]
    assert all((f"SEAL-204_{new}", old) in links for old, new in zip(chain, chain[1:], strict=False))
    assert (f"IMP-310_{facts['SUP-04']['revision']}", "A") in links
    assert (f"GSKT-118_{facts['SUP-06']['revision']}", facts["SUP-06"]["previous_revision"]) in links
    assert (f"COUP-115_{facts['SUP-07']['revision']}", "02") in links
    assert not any(new.startswith(("SHFT-150", "FLT-090")) for new, _ in links)
    status = {r.id: r.lifecycle_status for r in corpus.of(m.PartRevision)}
    for case, revision in {"SUP-05": "SEAL-204_B", "SUP-09": "SHFT-150_A", "SUP-10": "FLT-090_B"}.items():
        assert facts[case]["lifecycle_status"] == status[f"rev_{revision}"]


def test_every_deliberate_discrepancy_is_exercised(gold: GoldSet, corpus: Corpus):
    conflicts = [set(c.gold_evidence_ids) for c in gold.cases if c.family == "CONFLICT"]
    for d in corpus.seed["intentional_discrepancies"]:
        assert any(len(set(d["evidence"]) & cited) >= 2 for cited in conflicts), d["part"]


def test_conflict_cases_cite_more_than_one_document(gold: GoldSet, corpus: Corpus):
    for case in (c for c in gold.cases if c.family == "CONFLICT"):
        assert case.expected_status is AnswerStatus.REVIEW_REQUIRED
        versions = {
            corpus.pages[corpus.claims[e].page_id].document_version_id for e in case.gold_evidence_ids
        }
        assert len(versions) >= 2, case.id


def test_statuses_match_their_family(gold: GoldSet):
    for case in gold.cases:
        if case.family in ("EXTRACTION", "SUPERSESSION"):
            assert case.expected_status is AnswerStatus.CONFIRMED, case.id
        if case.family == "INSUFFICIENT_EVIDENCE" or (
            case.expected_rule and case.expected_rule.result is Applicability.UNKNOWN
        ):
            assert case.expected_status is AnswerStatus.INSUFFICIENT_EVIDENCE, case.id


def test_the_holdout_cases_are_sound(gold: GoldSet, corpus: Corpus):
    """Checked against the corpus only. Whether models pass them is for the benchmark to say."""
    holdout = load_gold_set(HOLDOUT_PATH)
    assert holdout.purpose == "holdout" and len(holdout.cases) == 20
    assert not {c.id for c in holdout.cases} & {c.id for c in gold.cases}
    assert not {c.question for c in holdout.cases} & {c.question for c in gold.cases}
    for case in holdout.cases:
        assert set(case.gold_evidence_ids) <= corpus.claims.keys(), case.id
        if case.expected_rule:
            serial = re.search(r"PX40-\d+", case.question)[0]
            result = _expected(corpus, case.expected_rule.change_ref, "PX-40", serial, case.as_of_date)
            assert result == case.expected_rule.result, case.id
        if case.family == "EXTRACTION":
            text = " ".join(corpus.claims[e].quote for e in case.gold_evidence_ids)
            assert all(str(v) in text for v in case.expected_facts.values()), case.id
