"""Compare what the current sources say about a part, and report agreement, conflict or a gap.

Authority rank only orders the evidence. It never settles a disagreement (docs/decisions.md, D1).
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from packages.contracts.enums import AnswerStatus, Applicability, VersionStatus
from packages.rules import RULE_SET_VERSION
from packages.rules.applicability import (
    ApplicabilityResult,
    contains,
    evaluate_item,
    is_excluded,
)
from packages.rules.facts import Facts, Family, Listing, Part, SerialRange, Source
from packages.rules.history import why_unusable


class Attribute(StrEnum):
    REVISION = "REVISION"
    SERIAL_RANGE = "SERIAL_RANGE"
    QUANTITY = "QUANTITY"


@dataclass(frozen=True)
class Statement:
    value: str  # what this source says, for example "fit B" or "do not fit B"
    source: Source
    evidence_ids: tuple[str, ...]
    fits: str | None = None
    forbids: str | None = None


@dataclass(frozen=True)
class Conflict:
    part: str
    attribute: Attribute
    statements: tuple[Statement, ...]  # most authoritative first

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return _evidence(self.statements)


@dataclass(frozen=True)
class SetAside:
    """A source that was found but may not support an answer."""

    reason: str
    statement: Statement


@dataclass(frozen=True)
class Assessment:
    status: AnswerStatus
    summary: str
    revision: str | None = None  # the revision to fit, only when CONFIRMED
    statements: tuple[Statement, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    notices: tuple[ApplicabilityResult, ...] = ()
    set_aside: tuple[SetAside, ...] = ()
    missing: tuple[str, ...] = ()
    rule_set_version: str = RULE_SET_VERSION
    policy_version: str | None = None

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        everything = [*self.statements, *(s for c in self.conflicts for s in c.statements)]
        notice_ids = tuple(e for n in self.notices for e in n.evidence_ids)
        aside = _evidence(a.statement for a in self.set_aside)
        return tuple(dict.fromkeys(_evidence(everything) + notice_ids + aside))


def _evidence(statements: Iterable[Statement]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(e for s in statements for e in s.evidence_ids))


def _gap(summary: str, *missing: str, **values) -> Assessment:
    return Assessment(AnswerStatus.INSUFFICIENT_EVIDENCE, summary, missing=missing, **values)


# --- which sources count -----------------------------------------------------------------------


def current_sources(facts: Facts, as_of: date) -> dict[str, str | None]:
    """Version id -> None if it counts on this date, or the reason it is only shown for context.

    Versions that were not issued yet, or had already been replaced, are left out completely.
    """
    result: dict[str, str | None] = {}
    issued: dict[str, list[Source]] = {}
    for source in facts.sources:
        if source.status is VersionStatus.DRAFT or source.authority_class in facts.policy.never_authoritative:
            result[source.version_id] = "draft, not released for use"
        elif source.issued_at is None:
            result[source.version_id] = "issue date unknown"
        elif source.issued_at <= as_of:
            issued.setdefault(source.document_id, []).append(source)
    for versions in issued.values():
        latest = max(v.issued_at for v in versions)
        for version in versions:
            replaced_later = any(
                s.document_id == version.document_id and s.issued_at and s.issued_at > as_of
                for s in facts.sources
            )
            withdrawn = version.status is VersionStatus.SUPERSEDED and not replaced_later
            if version.issued_at == latest and not withdrawn:
                result[version.version_id] = None
    return result


# --- statements about one part at one serial number ----------------------------------------------


@dataclass(frozen=True)
class _View:
    statements: tuple[Statement, ...]  # about the revision
    conflicts: tuple[Conflict, ...]
    notices: tuple[ApplicabilityResult, ...]
    set_aside: tuple[SetAside, ...]


def _covers(serials: SerialRange | None, number: int, family: Family) -> bool:
    if serials is None:
        return True
    inside = contains(serials, number, family)
    if inside is None:
        raise ValueError(f"unreadable serial range {serials}")
    return inside


def _notice_statements(
    facts: Facts, part: Part, number: int, as_of: date
) -> tuple[list[Statement], list[ApplicabilityResult]]:
    family = facts.families[part.family]
    results, applicable, statements = [], [], []
    for notice in facts.notices.values():
        for item in notice.items:
            if (notice.family, item.part) != (part.family, part.number):
                continue
            result = evaluate_item(notice, item, number, family, as_of)
            results.append(result)
            if result.result is Applicability.APPLICABLE:
                applicable.append((notice, item))
            elif notice.status == "APPROVED" and item.serials and is_excluded(item.serials, number, family):
                statements.append(
                    Statement(
                        f"{notice.change_ref} excludes this machine from revision {item.new}",
                        notice.source,
                        notice.exclusion_evidence_ids or item.evidence_ids,
                        forbids=item.new,
                    )
                )
    replaced = {item.previous for _, item in applicable}
    # In a chain A -> B -> C only the last step says what to fit. In a loop there is no last step.
    last = [pair for pair in applicable if pair[1].new not in replaced] or applicable
    for notice, item in applicable:
        statements.append(
            Statement(f"do not fit {item.previous}", notice.source, item.evidence_ids, forbids=item.previous)
        )
    for notice, item in last:
        statements.append(Statement(f"fit {item.new}", notice.source, item.evidence_ids, fits=item.new))
    return statements, results


def _disagree(facts: Facts, part: Part, attribute: Attribute, statements: list[Statement]) -> list[Conflict]:
    if len({s.value for s in statements}) < 2:
        return []
    ordered = sorted(statements, key=lambda s: (facts.policy.rank(s.source), s.source.version_id, s.value))
    return [Conflict(part.number, attribute, tuple(ordered))]


def _view(facts: Facts, part: Part, number: int, as_of: date) -> _View:
    family = facts.families[part.family]
    standing = current_sources(facts, as_of)
    listings = [
        x
        for x in facts.listings
        if (x.family, x.part) == (part.family, part.number) and x.source.version_id in standing
    ]
    counted = [x for x in listings if standing[x.source.version_id] is None]
    covering = [x for x in counted if _covers(x.serials, number, family)]

    def fit(x: Listing) -> Statement:
        return Statement(f"fit {x.revision}", x.source, x.evidence_ids, fits=x.revision)

    statements, notices = _notice_statements(facts, part, number, as_of)
    statements += [fit(x) for x in covering if x.revision]
    for revision in part.revisions:
        if reason := why_unusable(revision, as_of):
            statements.append(
                Statement(
                    f"{revision.code} {reason}",
                    revision.source,
                    (revision.evidence_id,),
                    forbids=revision.code,
                )
            )

    fitted = {s.fits for s in statements if s.fits}
    disputed = fitted if len(fitted) > 1 else fitted & {s.forbids for s in statements}
    conflicts = []
    if disputed:
        sides = [s for s in statements if s.fits or s.forbids in fitted]
        conflicts += _disagree(facts, part, Attribute.REVISION, sides)

    # A source that gives the part's own serial range also says where the part is not fitted.
    # Ranges are compared for the same revision only: "C from 1600" does not contradict "B from 1000".
    ranged = [x for x in counted if x.states_part_range]
    yes = [x for x in ranged if x in covering]
    no = [x for x in ranged if x not in covering and any(_same_revision(x, y) for y in yes)]
    if no:
        yes = [y for y in yes if any(_same_revision(x, y) for x in no)]
        sides = [Statement("fitted to this machine", y.source, y.evidence_ids) for y in yes]
        sides += [Statement("not fitted to this machine", x.source, x.evidence_ids) for x in no]
        conflicts += _disagree(facts, part, Attribute.SERIAL_RANGE, sides)

    quantities = [Statement(str(x.quantity), x.source, x.evidence_ids) for x in covering if x.quantity]
    conflicts += _disagree(facts, part, Attribute.QUANTITY, quantities)

    aside = [
        SetAside(standing[x.source.version_id], fit(x))
        for x in listings
        if standing[x.source.version_id] and x.revision and _covers(x.serials, number, family)
    ]
    return _View(tuple(statements), tuple(conflicts), tuple(notices), tuple(aside))


def _same_revision(a: Listing, b: Listing) -> bool:
    return a.revision is None or b.revision is None or a.revision == b.revision


def _segments(facts: Facts, part: Part) -> list[int]:
    """One serial number from every stretch in which no source changes what it says."""
    family = facts.families[part.family]
    ranges = [x.serials for x in facts.listings if (x.family, x.part) == (part.family, part.number)]
    ranges += [
        i.serials
        for n in facts.notices.values()
        for i in n.items
        if (n.family, i.part) == (part.family, part.number)
    ]
    points = {0}
    for r in filter(None, ranges):
        for first, last in ((r.first, r.last), *r.exclusions):
            start, end = family.parse(first), family.parse(last)
            points |= {p for p in (start, end + 1 if end is not None else None) if p is not None}
    return sorted(points)


# --- public questions ----------------------------------------------------------------------------


def _identify(
    facts: Facts, family_code: str | None, serial: str | None
) -> tuple[Family | None, int | None, Assessment | None]:
    family = facts.families.get(family_code or "")
    if family is None:
        return None, None, _gap(f"product family {family_code!r} is not configured", "product_family")
    if serial is None:
        return family, None, None
    number = family.parse(serial)
    if number is None:
        return family, None, _gap(f"{serial!r} is not a valid {family_code} serial", "machine_serial")
    return family, number, None


def assess_revision(
    facts: Facts,
    family_code: str | None,
    part_number: str,
    serial: str | None,
    as_of: date,
    revision: str | None = None,
) -> Assessment:
    """May this revision be fitted? Without a revision: which one should be?"""
    _, number, problem = _identify(facts, family_code, serial)
    if problem:
        return problem
    part = facts.parts.get((family_code, part_number))
    if part is None:
        return _gap(f"{part_number} is not in the document set", "part_number")
    if revision is not None and part.revision(revision) is None:
        known = tuple(Statement(f"{r.code} is recorded", r.source, (r.evidence_id,)) for r in part.revisions)
        return _gap(f"no record of {part_number} revision {revision}", "revision", statements=known)
    if number is not None:
        return _judge(facts, part, revision, _view(facts, part, number, as_of))
    return _same_everywhere(facts, part, as_of, lambda view: _judge(facts, part, revision, view))


def _same_everywhere(
    facts: Facts, part: Part, as_of: date, judge: Callable[[_View], Assessment]
) -> Assessment:
    """Answer without a serial only if the answer is the same for every machine that is covered."""
    views = [_view(facts, part, n, as_of) for n in _segments(facts, part)]
    answers = [judge(v) for v in views if any(s.fits for s in v.statements)]
    if not answers:
        return judge(views[0])
    if len({(a.status, a.revision) for a in answers}) == 1:
        return answers[0]
    return _gap(
        f"the answer for {part.number} depends on the machine serial",
        "machine_serial",
        statements=tuple(dict.fromkeys(s for a in answers for s in a.statements)),
        policy_version=facts.policy.version,
    )


def _judge(facts: Facts, part: Part, revision: str | None, view: _View) -> Assessment:
    fitted = {s.fits for s in view.statements if s.fits}
    forbidden = {s.forbids for s in view.statements if s.forbids}
    common = {
        "notices": view.notices,
        "set_aside": view.set_aside,
        "policy_version": facts.policy.version,
        "conflicts": tuple(c for c in view.conflicts if c.attribute is not Attribute.QUANTITY),
        "statements": view.statements,
    }
    name = part.number

    if revision is None:
        disputed = len(fitted) > 1 or bool(fitted & forbidden)
        answer = next(iter(fitted)) if len(fitted) == 1 else None
        rejected = False
    else:
        supported = revision in fitted
        opposed = revision in forbidden or bool(fitted - {revision})
        disputed, rejected = supported and opposed, opposed and not supported
        answer = revision if supported else None
        if rejected:  # disagreement about other revisions does not matter here
            common["conflicts"] = ()
    disputed = disputed or any(c.attribute is Attribute.SERIAL_RANGE for c in common["conflicts"])

    if disputed:
        return Assessment(AnswerStatus.REVIEW_REQUIRED, f"current sources disagree about {name}", **common)
    missing = tuple(dict.fromkeys(m for n in view.notices for m in n.missing))
    if missing:
        return _gap(f"a change notice for {name} cannot be evaluated", *missing, **common)
    if rejected:
        return Assessment(
            AnswerStatus.NOT_APPLICABLE, f"{name} revision {revision} may not be fitted", **common
        )
    if answer is None:
        return _gap(f"no current source says which {name} revision to fit", "applicability", **common)
    return Assessment(AnswerStatus.CONFIRMED, f"{name} revision {answer} applies", answer, **common)


def find_conflicts(
    facts: Facts, family_code: str, part_number: str, serial: str | None, as_of: date
) -> tuple[Conflict, ...]:
    """Every disagreement about a part, for one machine or, without a serial, for any machine."""
    _, number, problem = _identify(facts, family_code, serial)
    part = facts.parts.get((family_code, part_number))
    if problem or part is None:
        raise ValueError(problem.summary if problem else f"{part_number} is not in the document set")
    numbers = [number] if number is not None else _segments(facts, part)
    return tuple(dict.fromkeys(c for n in numbers for c in _view(facts, part, n, as_of).conflicts))


def assess_procedure(
    facts: Facts, family_code: str | None, procedure_ref: str, serial: str | None, as_of: date
) -> Assessment:
    """Can the current version of a service procedure be followed on this machine?

    Includes the parts of any procedure it tells the technician to carry out.
    """
    family, number, problem = _identify(facts, family_code, serial)
    if problem:
        return problem
    if number is None:
        return _gap("no machine serial was given", "machine_serial")
    standing = current_sources(facts, as_of)
    current = {
        p.ref: p
        for p in facts.procedures
        if p.family == family_code and standing.get(p.source.version_id, "not current") is None
    }
    todo, seen = [procedure_ref], {}
    while todo:
        ref = todo.pop()
        if ref in seen:
            continue
        if ref not in current:
            return _gap(f"no current version of procedure {ref} was found", "procedure")
        seen[ref] = current[ref]
        todo += current[ref].calls

    scope = tuple(Statement(f"{p.ref} scope", p.source, p.evidence_ids) for p in seen.values())
    common = {"statements": scope, "policy_version": facts.policy.version}
    outside = [p.ref for p in seen.values() if not _covers(p.serials, number, family)]
    if outside:
        summary = f"{', '.join(outside)} does not cover {serial}"
        return Assessment(AnswerStatus.NOT_APPLICABLE, summary, **common)

    parts = dict.fromkeys(part for p in seen.values() for part in p.parts)
    views = [_view(facts, facts.parts[family_code, part], number, as_of) for part in parts]
    common["notices"] = tuple(n for v in views for n in v.notices)
    conflicts = tuple(c for v in views for c in v.conflicts)
    if conflicts:
        names = ", ".join(dict.fromkeys(c.part for c in conflicts))
        summary = f"{procedure_ref} relies on disputed information about {names}"
        return Assessment(AnswerStatus.REVIEW_REQUIRED, summary, conflicts=conflicts, **common)
    missing = tuple(dict.fromkeys(m for n in common["notices"] for m in n.missing))
    if missing:
        return _gap(f"a change notice affecting {procedure_ref} cannot be evaluated", *missing, **common)
    return Assessment(AnswerStatus.CONFIRMED, f"no source contradicts {procedure_ref} for {serial}", **common)
