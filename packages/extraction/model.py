from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

from packages.contracts.enums import DocumentType, ExtractionMethod, VersionStatus

REVIEW_BELOW = 0.8  # a claim less certain than this must be checked by a person
RECOGNISED, DOUBTFUL = 0.6, 0.3  # the most a claim from a scan can reach, and if its reading is disputed


class Severity(StrEnum):
    INFO = "INFO"
    REVIEW = "REVIEW"


class FileRejected(Exception):
    """The file cannot be accepted or processed. The message is safe to show to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Finding:
    """Something the reader of the results should know about."""

    code: str
    message: str
    severity: Severity = Severity.REVIEW
    page: int | None = None


@dataclass(frozen=True)
class Line:
    text: str
    bbox: tuple[float, float, float, float]
    size: float
    furniture: bool = False  # running header or footer


@dataclass(frozen=True)
class Page:
    """One PDF page, or one sheet with its rows."""

    number: int
    text: str
    sheet_name: str | None = None
    width: float | None = None
    height: float | None = None
    lines: tuple[Line, ...] = ()
    words: tuple[tuple[float, float, float, float, str], ...] = ()
    tables: tuple[tuple[tuple[str, ...], ...], ...] = ()
    rows: tuple[tuple[int, tuple[str, ...]], ...] = ()
    recognised: bool = False  # read from a picture, so every value needs a person's confirmation
    doubtful: frozenset[str] = frozenset()  # words the readings of a scan did not agree on
    pieces: tuple[dict[str, Any], ...] = ()  # the text of a scan with its places, for correcting it


@dataclass
class ClaimDraft:
    page: int
    locator: dict[str, Any]
    quote: str
    subject_type: str
    subject_key: str
    predicate: str
    object: dict[str, Any]
    confidence: float
    method: ExtractionMethod


@dataclass(frozen=True)
class Declared:
    """Details the uploader stated about the file."""

    document_type: DocumentType | None = None
    document_ref: str | None = None
    version_label: str | None = None
    product_family: str | None = None
    issued_at: date | None = None
    effective_at: date | None = None


@dataclass
class Metadata:
    document_type: DocumentType | None = None
    type_confidence: float = 0.0
    document_ref: str | None = None  # identifies the document across versions
    title: str | None = None
    version_label: str | None = None
    status: VersionStatus | None = None
    product_family: str | None = None
    issued_at: date | None = None
    effective_at: date | None = None


@dataclass
class Extraction:
    metadata: Metadata = field(default_factory=Metadata)
    claims: list[ClaimDraft] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    @property
    def needs_review(self) -> bool:
        return any(f.severity is Severity.REVIEW for f in self.findings)
