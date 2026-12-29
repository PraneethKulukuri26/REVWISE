"""Rule behaviour on small hand-made inputs, including cases the PX-40 corpus does not contain."""

from dataclasses import replace
from datetime import date

import pytest

from packages.contracts.enums import AnswerStatus as Status
from packages.contracts.enums import Applicability as A
from packages.contracts.enums import LifecycleStatus as Life
from packages.contracts.enums import VersionStatus
from packages.rules.applicability import evaluate_notice
from packages.rules.assessment import (
    Attribute,
    assess_procedure,
    assess_revision,
    current_sources,
    find_conflicts,
)
from packages.rules.facts import (
    AuthorityPolicy,
    Facts,
    Family,
    Listing,
    Notice,
    NoticeItem,
    Part,
    Procedure,
    Revision,
    SerialRange,
    Source,
    Supersession,
)
from packages.rules.history import revision_history, why_unusable

START, DAY = date(2026, 1, 1), date(2026, 6, 1)


def source(name: str, authority: str = "CATALOG", **values) -> Source:
    defaults = {"document_id": name, "status": VersionStatus.RELEASED, "issued_at": START}
    return Source(name, title=name, label="1", authority_class=authority, **(defaults | values))


def revision(code: str, life: Life = Life.RELEASED, start: date | None = START, end: date | None = None):
    return Revision(code, life, start, end, source("master", "MASTER"), f"ev_{code}")


RANGE = SerialRange("F-100", "F-199")


def item(previous="A", new="B", serials: SerialRange | None = RANGE, part="P"):
    return NoticeItem(part, previous, new, serials, (f"ev_{previous}{new}",))


def notice(ref="N1", *items: NoticeItem, status="APPROVED", effective: date | None = DAY, family="F"):
    return Notice(ref, family, status, effective, source(ref, "ECN"), items or (item(),), (f"ev_{ref}_date",))


def listing(name: str, code: str | None, first="F-000", quantity=None, own=True, **values) -> Listing:
    return Listing("F", "P", code, quantity, SerialRange(first), own, source(name, **values), (f"ev_{name}",))


def facts(*notices: Notice, listings=(), codes="ABC", procedures=()) -> Facts:
    families = {"F": Family("F", r"F-(\d{3})"), "G": Family("G", r"G-(\d{3})")}
    part = Part("F", "P", tuple(revision(c) for c in codes))
    sources = {s.version_id: s for s in [x.source for x in (*notices, *listings, *procedures)]}
    policy = AuthorityPolicy("p1", {"ECN": 1, "MANUAL": 2, "CATALOG": 3}, frozenset({"UNRELIABLE"}))
    return Facts(policy, families, tuple(sources.values()), {("F", "P"): part},
                 {n.change_ref: n for n in notices}, tuple(listings), tuple(procedures))  # fmt: skip


# --- change notice applicability -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("serial", "expected"),
    [
        ("F-099", A.NOT_APPLICABLE),
        ("F-100", A.APPLICABLE),
        ("F-199", A.APPLICABLE),
        ("F-200", A.NOT_APPLICABLE),
    ],
)
def test_both_ends_of_a_range_are_included(serial, expected):
    assert evaluate_notice(facts(notice()), "N1", "F", serial, DAY).result is expected


@pytest.mark.parametrize(("day", "expected"), [(date(2026, 5, 31), A.NOT_APPLICABLE), (DAY, A.APPLICABLE)])
def test_the_effective_date_is_included(day, expected):
    assert evaluate_notice(facts(notice()), "N1", "F", "F-150", day).result is expected


@pytest.mark.parametrize(
    "serial", ["", None, "F-15", "F-1500", "f-150", " F-150", "F-150\n", "150", "F-1٥0", "F-150; DROP"]
)
def test_a_serial_that_does_not_match_in_full_is_unknown(serial):
    result = evaluate_notice(facts(notice()), "N1", "F", serial, DAY)
    assert (result.result, result.missing) == (A.UNKNOWN, ("machine_serial",))


def test_family_handling():
    f = facts(notice())
    assert evaluate_notice(f, "N1", "X", "X-150", DAY).missing == ("product_family",)
    assert evaluate_notice(f, "N1", None, "F-150", DAY).missing == ("product_family",)
    assert evaluate_notice(f, "N1", "G", "G-150", DAY).result is A.NOT_APPLICABLE
    assert evaluate_notice(f, "N9", "F", "F-150", DAY).missing == ("change_notice",)


def test_missing_effective_date_is_unknown_unless_the_serial_settles_it():
    f = facts(notice(effective=None))
    inside, outside = (evaluate_notice(f, "N1", "F", s, DAY) for s in ("F-150", "F-250"))
    assert (inside.result, inside.missing) == (A.UNKNOWN, ("effective_date",))
    assert outside.result is A.NOT_APPLICABLE


@pytest.mark.parametrize(
    "serials",
    [
        None,
        SerialRange("100"),
        SerialRange("F-199", "F-100"),
        SerialRange("F-100", None, (("F-1x", "F-199"),)),
    ],
)
def test_missing_or_unreadable_range_is_unknown(serials):
    result = evaluate_notice(facts(notice("N1", item(serials=serials))), "N1", "F", "F-150", DAY)
    assert (result.result, result.missing) == (A.UNKNOWN, ("serial_range",))


@pytest.mark.parametrize(
    ("status", "expected"),
    [("DRAFT", A.NOT_APPLICABLE), ("CANCELLED", A.NOT_APPLICABLE), ("SOMETHING_ELSE", A.UNKNOWN)],
)
def test_only_approved_notices_apply(status, expected):
    assert evaluate_notice(facts(notice(status=status)), "N1", "F", "F-150", DAY).result is expected


def test_separate_ranges_and_exclusions():
    first = item(serials=SerialRange("F-100", "F-199", (("F-120", "F-129"),)))
    f = facts(notice("N1", first, item(serials=SerialRange("F-300"))))
    results = {
        s: evaluate_notice(f, "N1", "F", s, DAY).result
        for s in ("F-119", "F-120", "F-129", "F-130", "F-250", "F-300")
    }
    applicable = {s for s, r in results.items() if r is A.APPLICABLE}
    assert applicable == {"F-119", "F-130", "F-300"}
    assert set(results.values()) == {A.APPLICABLE, A.NOT_APPLICABLE}


def test_one_unreadable_item_keeps_the_notice_unknown():
    f = facts(notice("N1", item(), item(serials=None)))
    assert evaluate_notice(f, "N1", "F", "F-250", DAY).result is A.UNKNOWN
    assert evaluate_notice(f, "N1", "F", "F-150", DAY).result is A.APPLICABLE


# --- revision history ------------------------------------------------------------------------------


def part_with(codes: str, *links: tuple[str, str]) -> Part:
    return Part("F", "P", tuple(revision(c) for c in codes),
                tuple(Supersession(new, old, f"ev_{old}{new}") for old, new in links))  # fmt: skip


def test_history_follows_links_not_letters():
    history = revision_history(part_with("ABC", ("C", "A"), ("A", "B"), ("A", "B")))
    assert history.chains == (("C", "A", "B"),)


def test_unlinked_revisions_are_not_ordered():
    assert revision_history(part_with("ABC", ("A", "B"))).chains == (("A", "B"), ("C",))


@pytest.mark.parametrize(
    "links",
    [[("A", "B"), ("A", "C")], [("A", "C"), ("B", "C")], [("A", "B"), ("B", "A")], [("A", "Z")]],
    ids=["split", "merge", "loop", "unrecorded"],
)
def test_an_unclear_history_is_reported_not_guessed(links):
    history = revision_history(part_with("ABC", *links))
    assert history.chains == () and history.problems


def test_lifecycle_uses_the_date_asked_about():
    old = revision("A", Life.OBSOLETE, START, DAY)
    assert why_unusable(old, date(2026, 5, 31)) is None
    assert "withdrawn" in why_unusable(old, DAY)
    assert "until" in why_unusable(revision("A", start=DAY), START)
    assert "review" in why_unusable(revision("A", Life.IN_REVIEW, None), DAY)
    assert "obsolete" in why_unusable(revision("A", Life.OBSOLETE, None), DAY)
    assert why_unusable(revision("A", Life.RESTRICTED), DAY) is None


# --- agreement and conflict --------------------------------------------------------------------------


def status(f: Facts, serial="F-150", code=None, day=DAY) -> Status:
    return assess_revision(f, "F", "P", serial, day, code).status


def test_agreeing_sources_confirm_the_revision():
    f = facts(notice(), listings=[listing("cat", "B")])
    assert assess_revision(f, "F", "P", "F-150", DAY).revision == "B"
    assert status(f, code="B") is Status.CONFIRMED
    assert status(f, code="A") is Status.NOT_APPLICABLE


def test_a_higher_ranked_source_does_not_settle_a_conflict():
    f = facts(notice(), listings=[listing("cat", "A")])
    answer = assess_revision(f, "F", "P", "F-150", DAY, "A")
    assert answer.status is Status.REVIEW_REQUIRED
    assert answer.conflicts[0].statements[0].source.authority_class == "ECN"
    assert {"ev_AB", "ev_cat"} <= set(answer.evidence_ids)


def test_a_revision_nobody_supports_is_rejected_even_if_others_are_disputed():
    f = facts(listings=[listing("cat", "A"), listing("bom", "B")])
    assert status(f) is status(f, code="A") is Status.REVIEW_REQUIRED
    assert status(f, code="C") is Status.NOT_APPLICABLE


def test_a_chain_of_notices_ends_at_the_last_revision():
    f = facts(notice("N1", item("A", "B")), notice("N2", item("B", "C")))
    assert assess_revision(f, "F", "P", "F-150", DAY).revision == "C"
    assert status(f, code="B") is Status.NOT_APPLICABLE


@pytest.mark.parametrize("second", [item("B", "A"), item("A", "C")], ids=["loop", "split"])
def test_contradicting_notices_go_to_review(second):
    assert status(facts(notice("N1"), notice("N2", second))) is Status.REVIEW_REQUIRED


def test_an_unknown_notice_prevents_confirmation():
    answer = assess_revision(
        facts(notice(effective=None), listings=[listing("cat", "A")]), "F", "P", "F-150", DAY
    )
    assert (answer.status, answer.missing) == (Status.INSUFFICIENT_EVIDENCE, ("effective_date",))


def test_a_released_source_listing_an_unreleased_revision_goes_to_review():
    f = facts(listings=[listing("cat", "B")])
    part = replace(f.parts["F", "P"], revisions=(revision("A"), revision("B", Life.IN_REVIEW, None)))
    assert status(replace(f, parts={("F", "P"): part})) is Status.REVIEW_REQUIRED


def test_no_statement_is_a_gap_not_a_rejection():
    assert status(facts(), code="A") is Status.INSUFFICIENT_EVIDENCE


@pytest.mark.parametrize(
    "values",
    [{"status": VersionStatus.DRAFT}, {"authority": "UNRELIABLE"}, {"issued_at": None}],
    ids=["draft", "unreliable", "undated"],
)
def test_sources_that_do_not_count_are_shown_but_not_used(values):
    f = facts(listings=[listing("cat", "A"), listing("other", "B", **values)])
    answer = assess_revision(f, "F", "P", "F-150", DAY)
    assert answer.revision == "A"
    assert [a.statement.fits for a in answer.set_aside] == ["B"]


def test_document_versions_are_chosen_by_date():
    old = source("v1", document_id="d", status=VersionStatus.SUPERSEDED)
    new = source("v2", document_id="d", issued_at=DAY)
    f = replace(facts(), sources=(old, new))
    assert current_sources(f, date(2026, 5, 31)) == {"v1": None}
    assert current_sources(f, DAY) == {"v2": None}
    assert current_sources(replace(f, sources=(old,)), DAY) == {}


def test_without_a_serial_the_answer_must_hold_for_every_machine():
    f = facts(notice(), listings=[listing("cat", "A")])
    assert assess_revision(f, "F", "P", None, DAY).missing == ("machine_serial",)
    same = facts(listings=[listing("cat", "A"), listing("man", "A", first="F-300", own=False)])
    assert assess_revision(same, "F", "P", None, DAY).revision == "A"


def test_without_a_serial_machines_just_past_a_range_are_considered():
    """A and B clash up to F-199, but from F-200 only A is listed, so the serial matters."""
    ends = replace(listing("man", "B", own=False), serials=SerialRange("F-000", "F-199"))
    f = facts(listings=[listing("cat", "A"), ends])
    assert assess_revision(f, "F", "P", None, DAY).missing == ("machine_serial",)


def test_quantity_and_serial_range_conflicts():
    f = facts(listings=[listing("cat", "A", quantity=2), listing("bom", "A", first="F-200", quantity=3)])
    found = {s: {c.attribute for c in find_conflicts(f, "F", "P", s, DAY)} for s in ("F-150", "F-250", None)}
    assert found["F-150"] == {Attribute.SERIAL_RANGE}
    assert found["F-250"] == {Attribute.QUANTITY}
    assert found[None] == {Attribute.SERIAL_RANGE, Attribute.QUANTITY}
    assert status(f, "F-150") is Status.REVIEW_REQUIRED


def test_a_different_revision_starting_later_is_not_a_range_conflict():
    f = facts(listings=[listing("cat", "A"), listing("bom", "B", first="F-200")])
    assert status(f, "F-150") is Status.CONFIRMED
    assert status(f, "F-200") is Status.REVIEW_REQUIRED


# --- procedures ---------------------------------------------------------------------------------------


def test_a_procedure_inherits_problems_from_the_procedures_it_calls():
    manual = source("man", "MANUAL")
    outer = Procedure("F", "SP-2", manual, None, (), ("SP-1",), ("ev_2",))
    inner = Procedure("F", "SP-1", manual, SerialRange("F-100"), ("P",), ("SP-2",), ("ev_1",))
    fits_a = [Listing("F", "P", "A", None, None, False, manual, ("ev_step",))]

    def check(f: Facts, serial: str | None = "F-150") -> Status:
        return assess_procedure(f, "F", "SP-2", serial, DAY).status

    assert check(facts(listings=fits_a, procedures=(outer, inner))) is Status.CONFIRMED
    assert check(facts(notice(), listings=fits_a, procedures=(outer, inner))) is Status.REVIEW_REQUIRED
    assert check(facts(listings=fits_a, procedures=(outer, inner)), "F-050") is Status.NOT_APPLICABLE
    assert check(facts(listings=fits_a, procedures=(outer, inner)), None) is Status.INSUFFICIENT_EVIDENCE
    assert check(facts(listings=fits_a, procedures=(outer,))) is Status.INSUFFICIENT_EVIDENCE
