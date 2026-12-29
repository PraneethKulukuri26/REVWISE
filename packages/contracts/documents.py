"""Responses of the document API. "Document" here means one uploaded file, that is, one version."""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from packages.contracts.enums import DocumentType, RunState, VersionStatus


class _Response(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RunSummary(_Response):
    id: str
    state: RunState
    published: bool
    parser_version: str
    extractor_version: str
    created_at: datetime
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None


class RunDetail(RunSummary):
    stages: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    part_references: list[dict[str, Any]]
    comparison: dict[str, Any] | None
    page_count: int
    claim_count: int


class DocumentSummary(_Response):
    id: str
    filename: str
    size_bytes: int
    checksum_sha256: str
    type: DocumentType | None
    title: str | None
    version_label: str | None
    status: VersionStatus | None
    issued_at: date | None
    effective_at: date | None
    created_at: datetime
    state: RunState
    published: bool  # whether the rules and search use one of its readings


class DocumentDetail(DocumentSummary):
    declared: dict[str, Any]
    latest_run: RunDetail
    runs: list[RunSummary]


class DocumentList(BaseModel):
    items: list[DocumentSummary]
    total: int


class UploadResult(BaseModel):
    id: str
    run_id: str
    state: RunState
    already_uploaded: bool


class ReprocessResult(BaseModel):
    run_id: str
    state: RunState
    already_waiting: bool


class PublishResult(BaseModel):
    published: bool
    conflicts_added: list[str]
    conflicts_resolved: list[str]


class HistoryEntry(_Response):
    actor_id: str
    action: str
    detail: dict[str, Any]
    created_at: datetime


class Passage(_Response):
    passage_id: str
    evidence_ids: list[str]
    document_id: str
    run_id: str
    document_type: DocumentType
    title: str
    version_label: str
    standing: str
    page: int
    sheet_name: str | None
    locator: dict[str, Any]
    quote: str
    matched_identifiers: list[str]
    channels: list[str]
    score: float


class SearchResponse(BaseModel):
    as_of: date
    passages: list[Passage]
    warnings: list[str]


class Evidence(_Response):
    id: str
    document_id: str
    run_id: str
    page: int
    sheet_name: str | None
    locator: dict[str, Any]
    quote: str
    subject_type: str
    subject_key: str
    predicate: str
    object: dict[str, Any]
    confidence: float
    extraction_method: str
    extractor_version: str


class EvidenceContext(BaseModel):
    id: str
    quote: str
    document_id: str
    title: str
    version_label: str | None
    status: VersionStatus | None
    issued_at: date | None
    page: int
    sheet_name: str | None
    row: int | None
    rows: list[Any] | None
    has_image: bool


class PageDetail(BaseModel):
    document_id: str
    run_id: str
    number: int
    sheet_name: str | None
    width: float | None
    height: float | None
    text: str
    rows: list[Any] | None
    pieces: list[Any] | None  # the text of a scanned page with its places: at, text, and was if corrected
    has_image: bool
    evidence: list[Evidence]
