from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from packages.contracts.enums import (
    AnswerStatus,
    DeliveryState,
    DraftKind,
    InvestigationState,
    Priority,
    ReviewState,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=1000)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Response(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class InvestigationContext(_Request):
    product_family: Name | None = None
    machine_serial: Name | None = None
    part_number: Name | None = None
    revision: Name | None = None
    change_ref: Name | None = None
    as_of_date: date | None = None
    # Published documents in which facts are to be looked up. Decisions always use all of them.
    document_ids: Annotated[list[str], Field(min_length=1, max_length=20)] | None = None


class InvestigationRequest(_Request):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=1000)]
    context: InvestigationContext = InvestigationContext()


class Answer(BaseModel):
    status: AnswerStatus
    summary: str
    findings: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    assumptions: list[str]
    warnings: list[str]
    missing_information: list[str]
    recommended_next_action: str
    rule_trace_ids: list[str]
    answered_by: str


class TraceEvent(_Response):
    id: str
    position: int
    tool: str
    input: dict[str, Any]
    output: dict[str, Any]
    is_error: bool
    duration_ms: int
    created_at: datetime


class InvestigationSummary(_Response):
    id: str
    question: str
    state: InvestigationState
    status: AnswerStatus | None  # PROCESSING_ERROR if the investigation failed
    created_at: datetime
    finished_at: datetime | None


class InvestigationDetail(InvestigationSummary):
    context: dict[str, Any]
    documents: dict[str, str]  # the chosen documents that are still published, with their names
    as_of: date
    answer: Answer | None
    error_code: str | None
    error_message: str | None
    provider: str | None
    model_id: str | None
    prompt_version: str | None
    usage: dict[str, int] | None
    trace: list[TraceEvent]
    review_case_id: str | None


class InvestigationList(BaseModel):
    items: list[InvestigationSummary]
    total: int


class Queued(BaseModel):
    id: str
    state: InvestigationState


class ReviewRequest(_Request):
    summary: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=1000)] | None
    ) = None
    priority: Priority = Priority.NORMAL


class ReviewCase(_Response):
    id: str
    investigation_id: str
    state: ReviewState
    priority: Priority
    summary: str
    conflict_ids: list[str]
    created_by: str
    created_at: datetime
    assignee_id: str | None
    decided_by: str | None
    decided_at: datetime | None
    reason: str | None
    people: dict[str, str] = {}  # the names behind the ids above


class ReviewEvent(_Response):
    action: str
    actor: str
    detail: dict[str, Any]
    created_at: datetime


class Assignment(_Request):
    assigned: bool  # true: the caller takes the case, false: it is free again


class Decision(_Request):
    decision: Literal[ReviewState.APPROVED, ReviewState.REJECTED, ReviewState.NEEDS_INFO]
    reason: Reason


class NotificationRequest(_Request):
    audience_context: Annotated[str, StringConstraints(max_length=300)] | None = None


class DeliveryRequest(_Request):
    again: bool = False  # the caller has looked and the earlier message did not arrive


class Delivery(BaseModel):
    state: DeliveryState
    error: str | None
    started_at: datetime


class DraftResult(BaseModel):
    draft_id: str
    kind: DraftKind
    draft: dict[str, Any]
