"""Does a change notice cover this machine on this date?

Each condition is met, not met or unknown. One condition that is not met settles the answer; otherwise
one unknown condition makes the whole answer UNKNOWN. A machine that cannot be identified is always UNKNOWN.
"""

from dataclasses import dataclass
from datetime import date

from packages.contracts.enums import Applicability
from packages.rules import RULE_SET_VERSION
from packages.rules.facts import Facts, Family, Notice, NoticeItem, SerialRange

_NOT_IN_FORCE = {"DRAFT", "REJECTED", "CANCELLED", "WITHDRAWN"}


@dataclass(frozen=True)
class Check:
    name: str
    met: bool | None  # None means unknown
    detail: str
    missing: str | None = None  # what would have to be supplied to settle an unknown


@dataclass(frozen=True)
class ApplicabilityResult:
    result: Applicability
    change_ref: str
    checks: tuple[Check, ...]
    evidence_ids: tuple[str, ...] = ()
    rule_set_version: str = RULE_SET_VERSION

    @property
    def missing(self) -> tuple[str, ...]:
        if self.result is not Applicability.UNKNOWN:
            return ()
        return tuple(dict.fromkeys(c.missing for c in self.checks if c.met is None and c.missing))


def contains(serials: SerialRange, number: int, family: Family) -> bool | None:
    """None if the range itself is unreadable, so a typing error in a source cannot decide a case."""
    first = family.parse(serials.first) if serials.first is not None else 0
    last = family.parse(serials.last) if serials.last is not None else None
    if first is None or (serials.last is not None and (last is None or last < first)):
        return None
    if number < first or (last is not None and number > last):
        return False
    excluded = is_excluded(serials, number, family)
    return None if excluded is None else not excluded


def is_excluded(serials: SerialRange, number: int, family: Family) -> bool | None:
    pairs = [(family.parse(a), family.parse(b)) for a, b in serials.exclusions]
    if any(a is None or b is None or b < a for a, b in pairs):
        return None
    return any(a <= number <= b for a, b in pairs)


def _combine(checks: tuple[Check, ...]) -> Applicability:
    if any(c.met is False for c in checks):
        return Applicability.NOT_APPLICABLE
    if any(c.met is None for c in checks):
        return Applicability.UNKNOWN
    return Applicability.APPLICABLE


def _status_check(notice: Notice) -> Check:
    met = True if notice.status == "APPROVED" else False if notice.status in _NOT_IN_FORCE else None
    return Check("notice_status", met, f"notice status is {notice.status}", "notice_status")


def _date_check(notice: Notice, as_of: date) -> Check:
    if notice.effective_date is None:
        return Check("effective_date", None, "the notice gives no effective date", "effective_date")
    return Check(
        "effective_date",
        as_of >= notice.effective_date,
        f"effective {notice.effective_date}, checked for {as_of}",
    )


def _serial_check(item: NoticeItem, number: int, family: Family) -> Check:
    if item.serials is None:
        return Check("serial_range", None, f"no serial range is stated for {item.part}", "serial_range")
    inside = contains(item.serials, number, family)
    if inside is None:
        return Check("serial_range", None, f"the serial range for {item.part} is unreadable", "serial_range")
    s = item.serials
    text = f"{s.first or 'the first machine'} to {s.last}" if s.last else f"{s.first} onward"
    if s.exclusions:
        text += " except " + ", ".join(f"{a} to {b}" for a, b in s.exclusions)
    return Check("serial_range", inside, f"{item.part}: {'inside' if inside else 'outside'} {text}")


def evaluate_item(
    notice: Notice, item: NoticeItem, number: int, family: Family, as_of: date
) -> ApplicabilityResult:
    """Evaluate one item for a serial number already parsed with the notice's own family."""
    checks = (_status_check(notice), _date_check(notice, as_of), _serial_check(item, number, family))
    evidence = item.evidence_ids + notice.date_evidence_ids
    if item.serials and item.serials.exclusions:
        evidence += notice.exclusion_evidence_ids
    return ApplicabilityResult(_combine(checks), notice.change_ref, checks, evidence)


def evaluate_notice(
    facts: Facts, change_ref: str, family_code: str | None, serial: str | None, as_of: date
) -> ApplicabilityResult:
    """A notice covers a machine if at least one of its items does."""

    def unknown(name: str, detail: str) -> ApplicabilityResult:
        return ApplicabilityResult(Applicability.UNKNOWN, change_ref, (Check(name, None, detail, name),))

    notice = facts.notices.get(change_ref)
    if notice is None:
        return unknown("change_notice", f"{change_ref} is not in the document set")
    if not family_code:
        return unknown("product_family", "no product family was given")
    family = facts.families.get(family_code)
    if family is None:
        return unknown("product_family", f"product family {family_code} is not configured")
    if not serial:
        return unknown("machine_serial", "no machine serial was given")
    number = family.parse(serial)
    if number is None:
        return unknown("machine_serial", f"{serial!r} is not a valid {family_code} serial")
    if notice.family != family_code:
        check = Check("product_family", False, f"the notice is for {notice.family}, not {family_code}")
        return ApplicabilityResult(Applicability.NOT_APPLICABLE, change_ref, (check,))
    if not notice.items:
        return unknown("notice_items", f"{change_ref} lists no affected items")

    results = [evaluate_item(notice, item, number, family, as_of) for item in notice.items]
    for wanted in (Applicability.APPLICABLE, Applicability.UNKNOWN, Applicability.NOT_APPLICABLE):
        chosen = [r for r in results if r.result is wanted]
        if chosen:
            break
    return ApplicabilityResult(
        wanted,
        change_ref,
        tuple(dict.fromkeys(c for r in chosen for c in r.checks)),
        tuple(dict.fromkeys(e for r in chosen for e in r.evidence_ids)),
    )
