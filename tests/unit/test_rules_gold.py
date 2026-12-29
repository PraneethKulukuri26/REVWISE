"""Run the rules on the PX-40 corpus and compare with the hand-written gold labels.

Choosing which rule answers a question is the agent's job later, so it is written out here by hand.
Cases about plain document lookup or wording (EXT and part of INS) are not rule questions.
"""

from datetime import date

import pytest

from packages.contracts.enums import AnswerStatus, Applicability, LifecycleStatus
from packages.contracts.evaluation import GoldCase, load_gold_set
from packages.domain.corpus import Corpus
from packages.domain.facts_loader import facts_from_records
from packages.rules.applicability import evaluate_notice
from packages.rules.assessment import Attribute, assess_procedure, assess_revision, find_conflicts
from packages.rules.facts import Facts
from packages.rules.history import revision_history, why_unusable

CASES = {c.id: c for c in load_gold_set().cases}
AS_STATUS = {
    Applicability.APPLICABLE: AnswerStatus.CONFIRMED,
    Applicability.NOT_APPLICABLE: AnswerStatus.NOT_APPLICABLE,
    Applicability.UNKNOWN: AnswerStatus.INSUFFICIENT_EVIDENCE,
}
NOTICE_QUESTIONS = [f"SER-{n:02}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 10)] + ["INS-02", "INS-03"]
REVISION_QUESTIONS = [
    "SER-09", "CON-01", "CON-02", "CON-03", "CON-06", "CON-07", "CON-09", "CON-10",
    "INS-01", "INS-04", "INS-08",
]  # fmt: skip


@pytest.fixture(scope="module")
def facts(corpus: Corpus) -> Facts:
    return facts_from_records(corpus.records)


def revision_answer(facts: Facts, case: GoldCase):
    c = case.context
    return assess_revision(
        facts, c.product_family, c.part_number, c.machine_serial, case.as_of_date, c.revision
    )


@pytest.mark.parametrize("case_id", [c.id for c in CASES.values() if c.expected_rule])
def test_notice_result(facts: Facts, case_id: str):
    case = CASES[case_id]
    result = evaluate_notice(
        facts,
        case.expected_rule.change_ref,
        case.context.product_family,
        case.context.machine_serial,
        case.as_of_date,
    )
    assert result.result is case.expected_rule.result
    if case_id in NOTICE_QUESTIONS:
        assert AS_STATUS[result.result] is case.expected_status
        assert set(result.missing) == set(case.missing_information)
        # SER-01 also cites the "earlier machines keep B" sentence, which belongs to the revision answer.
        assert set(case.gold_evidence_ids) - {"ev_ecn-0241_retained"} <= set(result.evidence_ids)


@pytest.mark.parametrize("case_id", REVISION_QUESTIONS)
def test_revision_answer(facts: Facts, case_id: str):
    case = CASES[case_id]
    answer = revision_answer(facts, case)
    assert answer.status is case.expected_status
    assert set(answer.missing) == set(case.missing_information)
    # CON-10 also cites the draft's cover page, which only says that it is a draft.
    assert set(case.gold_evidence_ids) - {"ev_man-r3_status"} <= set(answer.evidence_ids)


@pytest.mark.parametrize(
    ("case_id", "attribute"), [("CON-05", Attribute.QUANTITY), ("CON-08", Attribute.SERIAL_RANGE)]
)
def test_attribute_conflicts(facts: Facts, case_id: str, attribute: Attribute):
    c = CASES[case_id]
    (conflict,) = find_conflicts(
        facts, c.context.product_family, c.context.part_number, c.context.machine_serial, c.as_of_date
    )
    assert conflict.attribute is attribute
    assert set(c.gold_evidence_ids) <= set(conflict.evidence_ids)


def test_procedure_answer(facts: Facts):
    case = CASES["CON-04"]
    answer = assess_procedure(facts, "PX-40", "SP-04", case.context.machine_serial, case.as_of_date)
    assert answer.status is case.expected_status
    assert set(case.gold_evidence_ids) <= set(answer.evidence_ids)


def test_supersession_answers(facts: Facts):
    def chains(part: str):
        return revision_history(facts.parts["PX-40", part]).chains

    assert chains("SEAL-204") == (tuple(CASES["SUP-03"].expected_facts["chain"]),)
    assert chains("IMP-310") == (("A", "B"),)
    assert chains("GSKT-118") == (("P2", "A"),)
    assert chains("COUP-115") == (("02", "A1"),)
    assert chains("SHFT-150") == (("A",),)
    assert chains("FLT-090") == (("A",), ("B",))  # B is only proposed
    seal_b = facts.parts["PX-40", "SEAL-204"].revision("B")
    assert seal_b.lifecycle is LifecycleStatus.RESTRICTED
    assert why_unusable(seal_b, CASES["SUP-05"].as_of_date) is None
    assert [i.part for i in facts.notices["ECN-0238"].items] == ["IMP-310"]


def test_replacing_the_impeller_is_blocked_by_the_seal_conflict(facts: Facts):
    """SP-05 looks clean on its own but sends the technician back to SP-04 step 3, which fits the seal."""
    answer = assess_procedure(facts, "PX-40", "SP-05", "PX40-1642", date(2026, 12, 15))
    assert answer.status is AnswerStatus.REVIEW_REQUIRED
    assert "SEAL-204" in {c.part for c in answer.conflicts}


def test_seal_answer_for_every_possible_serial(facts: Facts):
    """Sweep all 10,000 serials on both sides of the effective date."""
    for day, first_disputed in ((date(2026, 10, 31), None), (date(2026, 11, 1), 1600)):
        for n in range(10_000):
            answer = assess_revision(facts, "PX-40", "SEAL-204", f"PX40-{n:04}", day)
            disputed = first_disputed is not None and n >= first_disputed
            expected = (AnswerStatus.REVIEW_REQUIRED, None) if disputed else (AnswerStatus.CONFIRMED, "B")
            assert (answer.status, answer.revision) == expected, (n, day)
