"""Plain inputs for the rules, independent of how they are stored."""

import re
from dataclasses import dataclass, field
from datetime import date

from packages.contracts.enums import LifecycleStatus, VersionStatus


@dataclass(frozen=True)
class Family:
    code: str
    serial_pattern: str

    def parse(self, serial: str | None) -> int | None:
        """The serial's number, or None if it does not match the family's format in full."""
        match = re.fullmatch(self.serial_pattern, serial or "", re.ASCII)
        return int(match[1]) if match else None


@dataclass(frozen=True)
class Source:
    version_id: str
    document_id: str
    title: str
    label: str
    authority_class: str
    status: VersionStatus
    issued_at: date | None


@dataclass(frozen=True)
class Revision:
    code: str
    lifecycle: LifecycleStatus
    valid_from: date | None
    valid_to: date | None  # the first day the revision is no longer valid
    source: Source
    evidence_id: str


@dataclass(frozen=True)
class Supersession:
    new: str
    previous: str
    evidence_id: str


@dataclass(frozen=True)
class Part:
    family: str
    number: str
    revisions: tuple[Revision, ...]
    supersessions: tuple[Supersession, ...] = ()

    def revision(self, code: str) -> Revision | None:
        return next((r for r in self.revisions if r.code == code), None)


@dataclass(frozen=True)
class SerialRange:
    """Serials exactly as written in the source. Both ends are included; None means open."""

    first: str | None
    last: str | None = None
    exclusions: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class NoticeItem:
    part: str
    previous: str
    new: str
    serials: SerialRange | None  # None means the notice does not state which serials it covers
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class Notice:
    change_ref: str
    family: str
    status: str
    effective_date: date | None
    source: Source
    items: tuple[NoticeItem, ...]
    date_evidence_ids: tuple[str, ...] = ()
    exclusion_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Listing:
    """One source saying that a part is fitted, optionally with a revision and quantity."""

    family: str
    part: str
    revision: str | None
    quantity: int | None
    serials: SerialRange | None  # None means every machine in the family
    states_part_range: bool  # False when serials only describe the procedure around the part
    source: Source
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class Procedure:
    family: str
    ref: str
    source: Source
    serials: SerialRange | None
    parts: tuple[str, ...]
    calls: tuple[str, ...]  # other procedures its steps tell the technician to carry out
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class AuthorityPolicy:
    version: str
    ranks: dict[str, int]
    never_authoritative: frozenset[str]

    def rank(self, source: Source) -> int:
        return self.ranks.get(source.authority_class, max(self.ranks.values(), default=0) + 1)


@dataclass(frozen=True)
class Facts:
    policy: AuthorityPolicy
    families: dict[str, Family]
    sources: tuple[Source, ...]
    parts: dict[tuple[str, str], Part]
    notices: dict[str, Notice]
    listings: tuple[Listing, ...]
    procedures: tuple[Procedure, ...] = field(default=())
