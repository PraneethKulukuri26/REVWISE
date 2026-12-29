"""Knowledge-layer tables.

Every tenant-owned table has the primary key (tenant_id, id) and every foreign key includes
tenant_id, so the database itself rejects a row that points at another tenant's record.
"""

from datetime import date, datetime
from typing import Any
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    MetaData,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from packages.contracts.enums import (
    BenchmarkState,
    DeliveryState,
    DocumentType,
    DraftKind,
    ExtractionMethod,
    InvestigationState,
    LifecycleStatus,
    PartRelation,
    Priority,
    ReviewState,
    Role,
    RunState,
    VersionStatus,
)
from packages.rules.assessment import Attribute


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {
        str: Text,
        dict[str, Any]: JSONB(none_as_null=True),
        list[Any]: JSONB(none_as_null=True),
        datetime: DateTime(timezone=True),
    }


def _fk(column: str, table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["tenant_id", column], [f"{table}.tenant_id", f"{table}.id"])


def _one_of(column: str, enum: type) -> CheckConstraint:
    allowed = ", ".join(f"'{member.value}'" for member in enum)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    status: Mapped[str]
    config: Mapped[dict[str, Any]]


class TenantOwned(Base):
    __abstract__ = True
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(primary_key=True)
    display_name: Mapped[str]
    status: Mapped[str]


class Membership(TenantOwned):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"), _one_of("role", Role))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    role: Mapped[str]
    status: Mapped[str]


class ApiToken(Base):
    """Only the hash is stored, so a copy of the database does not reveal usable tokens."""

    __tablename__ = "api_tokens"
    __table_args__ = (_fk("membership_id", "memberships"),)
    token_sha256: Mapped[str] = mapped_column(primary_key=True)
    tenant_id: Mapped[str]
    membership_id: Mapped[str]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


class ProductFamily(TenantOwned):
    __tablename__ = "product_families"
    __table_args__ = (UniqueConstraint("tenant_id", "code"),)
    code: Mapped[str]
    name: Mapped[str]
    serial_pattern: Mapped[str]  # regex with one numeric group; serials are never compared as text


# --- Documents and evidence --------------------------------------------------------------------


class Document(TenantOwned):
    """A document across all its versions, such as "PX-40 Service Manual"."""

    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("tenant_id", "type", "document_ref"), _one_of("type", DocumentType))
    type: Mapped[str]
    document_ref: Mapped[str]
    title: Mapped[str]


class DocumentVersion(TenantOwned):
    """One file. The fields that may be null are filled in once the file has been read."""

    __tablename__ = "document_versions"
    __table_args__ = (
        _fk("document_id", "documents"),
        UniqueConstraint("tenant_id", "document_id", "version_label"),
        UniqueConstraint("tenant_id", "checksum_sha256"),
        _one_of("status", VersionStatus),
    )
    document_id: Mapped[str | None]
    version_label: Mapped[str | None]
    status: Mapped[str | None]
    authority_class: Mapped[str | None]
    product_family: Mapped[str | None]  # the code, when the document or uploader states it
    issued_at: Mapped[date | None]
    effective_at: Mapped[date | None]
    source_uri: Mapped[str]
    checksum_sha256: Mapped[str]
    filename: Mapped[str]
    size_bytes: Mapped[int]
    declared: Mapped[dict[str, Any]]  # details the uploader stated
    uploaded_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))  # null for seeded files
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ExtractionRun(TenantOwned):
    """One attempt at reading a file. Reprocessing adds a run and keeps the earlier ones."""

    __tablename__ = "extraction_runs"
    __table_args__ = (
        _fk("document_version_id", "document_versions"),
        _one_of("state", RunState),
        Index(
            "uq_extraction_runs_published",
            "tenant_id",
            "document_version_id",
            unique=True,
            postgresql_where=text("published"),
        ),
        Index(
            "uq_extraction_runs_waiting",
            "tenant_id",
            "document_version_id",
            unique=True,
            postgresql_where=text("state = 'RECEIVED'"),
        ),
    )
    document_version_id: Mapped[str]
    state: Mapped[str]
    published: Mapped[bool]  # true when the rules use this run's claims
    parser_version: Mapped[str]
    extractor_version: Mapped[str]
    attempts: Mapped[int]
    requested_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]
    stages: Mapped[list[Any]]
    findings: Mapped[list[Any]]
    part_references: Mapped[list[Any]]
    comparison: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # What people changed in the text of scanned pages before this reading: page, box, was, text, by, at
    corrections: Mapped[list[Any]] = mapped_column(default=list)
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]


class DocumentPage(TenantOwned):
    """One PDF page or one spreadsheet sheet."""

    __tablename__ = "document_pages"
    __table_args__ = (
        _fk("document_version_id", "document_versions"),
        _fk("run_id", "extraction_runs"),
        UniqueConstraint("tenant_id", "run_id", "number"),
    )
    document_version_id: Mapped[str]
    run_id: Mapped[str]
    number: Mapped[int]
    sheet_name: Mapped[str | None]
    width: Mapped[float | None]
    height: Mapped[float | None]
    rows: Mapped[list[Any] | None] = mapped_column(JSONB(none_as_null=True))  # [row number, [cells]]
    # The text of a scanned page with its places, so that it can be corrected
    pieces: Mapped[list[Any] | None] = mapped_column(JSONB(none_as_null=True))
    extracted_text: Mapped[str]
    content_hash: Mapped[str]


class EvidenceClaim(TenantOwned):
    __tablename__ = "evidence_claims"
    __table_args__ = (
        _fk("page_id", "document_pages"),
        Index(None, "tenant_id", "subject_type", "subject_key", "predicate"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_range"),
        CheckConstraint("quote <> ''", name="quote_present"),
        _one_of("extraction_method", ExtractionMethod),
    )
    page_id: Mapped[str]
    locator: Mapped[dict[str, Any]]
    quote: Mapped[str]
    subject_type: Mapped[str]
    subject_key: Mapped[str]
    predicate: Mapped[str]
    object: Mapped[dict[str, Any]]
    confidence: Mapped[float]
    extraction_method: Mapped[str]
    extractor_version: Mapped[str]


class EvidenceChunk(TenantOwned):
    """A searchable passage: one paragraph, procedure step or table row. Can always be rebuilt."""

    __tablename__ = "evidence_chunks"
    __table_args__ = (
        _fk("page_id", "document_pages"),
        _fk("run_id", "extraction_runs"),
        Index("ix_evidence_chunks_search_vector", "search_vector", postgresql_using="gin"),
        Index("ix_evidence_chunks_identifiers", "identifiers", postgresql_using="gin"),
        Index(None, "tenant_id", "run_id"),
    )
    run_id: Mapped[str]
    page_id: Mapped[str]
    position: Mapped[int]
    locator: Mapped[dict[str, Any]]
    quote: Mapped[str]  # exactly as in the document
    search_text: Mapped[str]  # with the document title and heading, so that a passage makes sense alone
    identifiers: Mapped[list[str]] = mapped_column(ARRAY(Text))  # parts, serials, notices and procedures
    evidence_ids: Mapped[list[str]] = mapped_column(ARRAY(Text))  # claims made by this passage
    search_vector: Mapped[Any] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english'::regconfig, search_text)", persisted=True)
    )
    embedding: Mapped[Any | None] = mapped_column(Vector(384))
    embedding_model: Mapped[str | None]


class AuditEvent(TenantOwned):
    """Who did what. Rows can be added but not changed."""

    __tablename__ = "audit_events"
    __table_args__ = (Index(None, "tenant_id", "subject_id", "created_at"),)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str]
    subject_id: Mapped[str]
    detail: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


def audit(tenant_id: str, actor_id: str, action: str, subject_id: str, detail: dict[str, Any]) -> AuditEvent:
    return AuditEvent(
        tenant_id=tenant_id,
        id=f"ae_{uuid4().hex}",
        actor_id=actor_id,
        action=action,
        subject_id=subject_id,
        detail=detail,
    )


# --- Investigations and reviews ----------------------------------------------------------------


class Investigation(TenantOwned):
    __tablename__ = "investigations"
    __table_args__ = (Index(None, "tenant_id", "created_at"), _one_of("state", InvestigationState))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    question: Mapped[str]
    context: Mapped[dict[str, Any]]
    as_of: Mapped[date]
    state: Mapped[str]
    attempts: Mapped[int]
    provider: Mapped[str | None]
    model_id: Mapped[str | None]  # the model that really answered
    prompt_version: Mapped[str | None]
    answer: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class ToolEvent(TenantOwned):
    """One tool call of an investigation, exactly as made. Rows can be added but not changed."""

    __tablename__ = "tool_events"
    __table_args__ = (
        _fk("investigation_id", "investigations"),
        UniqueConstraint("tenant_id", "investigation_id", "position"),
    )
    investigation_id: Mapped[str]
    position: Mapped[int]
    tool: Mapped[str]
    input: Mapped[dict[str, Any]]
    output: Mapped[dict[str, Any]]
    is_error: Mapped[bool]
    duration_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ReviewCase(TenantOwned):
    __tablename__ = "review_cases"
    __table_args__ = (
        _fk("investigation_id", "investigations"),
        UniqueConstraint("tenant_id", "investigation_id"),
        _one_of("state", ReviewState),
        _one_of("priority", Priority),
    )
    investigation_id: Mapped[str]
    state: Mapped[str]
    priority: Mapped[str]
    summary: Mapped[str]
    conflict_ids: Mapped[list[Any]]
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    assignee_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]
    reason: Mapped[str | None]


class Draft(TenantOwned):
    """An impact report, a dealer notification or a Slack message. Never changed once it is stored."""

    __tablename__ = "drafts"
    __table_args__ = (
        _fk("investigation_id", "investigations"),
        _fk("review_case_id", "review_cases"),
        _one_of("kind", DraftKind),
    )
    investigation_id: Mapped[str]
    review_case_id: Mapped[str | None]
    kind: Mapped[str]
    body: Mapped[dict[str, Any]]
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Delivery(TenantOwned):
    """A Slack message on its way or delivered. One per draft, so that nothing is sent twice by accident."""

    __tablename__ = "deliveries"
    __table_args__ = (
        _fk("draft_id", "drafts"),
        UniqueConstraint("tenant_id", "draft_id"),
        _one_of("state", DeliveryState),
    )
    draft_id: Mapped[str]
    state: Mapped[str]
    error: Mapped[str | None]
    sent_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]


class Discrepancy(TenantOwned):
    """Something the current documents disagree about, found without a question. Open until they agree."""

    __tablename__ = "discrepancies"
    __table_args__ = (
        _one_of("attribute", Attribute),
        Index(
            "uq_discrepancies_open",
            "tenant_id",
            "product_family",
            "part_number",
            "attribute",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )
    product_family: Mapped[str]
    part_number: Mapped[str]
    attribute: Mapped[str]
    details: Mapped[dict[str, Any]]  # which document says what, and the machines concerned
    first_seen_at: Mapped[datetime]
    changed_at: Mapped[datetime]
    resolved_at: Mapped[datetime | None]
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    due_on: Mapped[date | None]
    note: Mapped[str | None]


class BenchmarkRun(TenantOwned):
    """One model answering all gold cases, with everything needed to repeat it."""

    __tablename__ = "benchmark_runs"
    __table_args__ = (Index(None, "tenant_id", "created_at"), _one_of("state", BenchmarkState))
    state: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str]
    versions: Mapped[dict[str, Any]]  # gold set, corpus, prompt, tools, rules and embedding model
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error_message: Mapped[str | None]


class BenchmarkResult(TenantOwned):
    __tablename__ = "benchmark_results"
    __table_args__ = (_fk("run_id", "benchmark_runs"), UniqueConstraint("tenant_id", "run_id", "case_id"))
    run_id: Mapped[str]
    case_id: Mapped[str]
    family: Mapped[str]
    passed: Mapped[bool]
    expected_status: Mapped[str]
    status: Mapped[str]
    grades: Mapped[dict[str, Any]]
    answer: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    tool_calls: Mapped[list[Any]]
    model_id: Mapped[str | None]
    usage: Mapped[dict[str, Any]]
    latency_ms: Mapped[int]


# --- Parts -------------------------------------------------------------------------------------


class Part(TenantOwned):
    __tablename__ = "parts"
    __table_args__ = (
        _fk("product_family_id", "product_families"),
        UniqueConstraint("tenant_id", "product_family_id", "part_number"),
    )
    product_family_id: Mapped[str]
    part_number: Mapped[str]
    description: Mapped[str]


class PartRevision(TenantOwned):
    __tablename__ = "part_revisions"
    __table_args__ = (
        _fk("part_id", "parts"),
        _fk("evidence_id", "evidence_claims"),
        UniqueConstraint("tenant_id", "part_id", "revision_code"),
        _one_of("lifecycle_status", LifecycleStatus),
    )
    part_id: Mapped[str]
    revision_code: Mapped[str]  # opaque: order comes from part_revision_supersessions, never from the text
    lifecycle_status: Mapped[str]
    valid_from: Mapped[date | None]
    valid_to: Mapped[date | None]
    evidence_id: Mapped[str]


class PartRevisionSupersession(TenantOwned):
    """One source's statement that a revision replaces another. Sources may repeat or disagree."""

    __tablename__ = "part_revision_supersessions"
    __table_args__ = (
        _fk("new_revision_id", "part_revisions"),
        _fk("previous_revision_id", "part_revisions"),
        _fk("evidence_id", "evidence_claims"),
        CheckConstraint("new_revision_id <> previous_revision_id", name="not_self"),
    )
    new_revision_id: Mapped[str]
    previous_revision_id: Mapped[str]
    evidence_id: Mapped[str]


class BomItem(TenantOwned):
    __tablename__ = "bom_items"
    __table_args__ = (
        _fk("document_version_id", "document_versions"),
        _fk("parent_revision_id", "part_revisions"),
        _fk("child_revision_id", "part_revisions"),
        _fk("evidence_id", "evidence_claims"),
        UniqueConstraint("tenant_id", "document_version_id", "parent_revision_id", "item_ref"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
    )
    document_version_id: Mapped[str]
    parent_revision_id: Mapped[str]
    child_revision_id: Mapped[str]
    item_ref: Mapped[int]
    quantity: Mapped[int]
    serial_from: Mapped[str]
    evidence_id: Mapped[str]


# --- Change notices and machines ---------------------------------------------------------------


class ChangeNotice(TenantOwned):
    __tablename__ = "change_notices"
    __table_args__ = (
        _fk("document_version_id", "document_versions"),
        _fk("product_family_id", "product_families"),
        UniqueConstraint("tenant_id", "change_ref"),
    )
    document_version_id: Mapped[str]
    product_family_id: Mapped[str]
    change_ref: Mapped[str]
    status: Mapped[str]
    effective_date: Mapped[date | None]  # null means unknown, never "already effective"


class SerialRange(TenantOwned):
    """Inclusive at both ends. A null end_value means the range is open."""

    __tablename__ = "serial_ranges"
    __table_args__ = (_fk("product_family_id", "product_families"),)
    product_family_id: Mapped[str]
    start_value: Mapped[str]
    end_value: Mapped[str | None]
    exclusions: Mapped[list[Any]]  # inclusive [first, last] pairs


class ChangeNoticeItem(TenantOwned):
    __tablename__ = "change_notice_items"
    __table_args__ = (
        _fk("change_notice_id", "change_notices"),
        _fk("previous_revision_id", "part_revisions"),
        _fk("new_revision_id", "part_revisions"),
        _fk("serial_range_id", "serial_ranges"),
        _fk("evidence_id", "evidence_claims"),
        UniqueConstraint("tenant_id", "change_notice_id", "item_no"),
    )
    change_notice_id: Mapped[str]
    item_no: Mapped[int]
    previous_revision_id: Mapped[str]
    new_revision_id: Mapped[str]
    serial_range_id: Mapped[str | None]  # null means applicability was not stated
    evidence_id: Mapped[str]


class Machine(TenantOwned):
    __tablename__ = "machines"
    __table_args__ = (
        _fk("product_family_id", "product_families"),
        _fk("evidence_id", "evidence_claims"),
        UniqueConstraint("tenant_id", "product_family_id", "serial"),
    )
    product_family_id: Mapped[str]
    serial: Mapped[str]
    build_date: Mapped[date]
    site: Mapped[str]
    evidence_id: Mapped[str]


# --- Service procedures ------------------------------------------------------------------------


class Procedure(TenantOwned):
    __tablename__ = "procedures"
    __table_args__ = (
        _fk("document_version_id", "document_versions"),
        UniqueConstraint("tenant_id", "document_version_id", "procedure_ref"),
    )
    document_version_id: Mapped[str]
    procedure_ref: Mapped[str]
    title: Mapped[str]


class ProcedureStep(TenantOwned):
    __tablename__ = "procedure_steps"
    __table_args__ = (
        _fk("procedure_id", "procedures"),
        _fk("evidence_id", "evidence_claims"),
        UniqueConstraint("tenant_id", "procedure_id", "step_no"),
    )
    procedure_id: Mapped[str]
    step_no: Mapped[int]
    instruction_text: Mapped[str]
    evidence_id: Mapped[str]


class ProcedurePartLink(TenantOwned):
    __tablename__ = "procedure_part_links"
    __table_args__ = (
        _fk("procedure_step_id", "procedure_steps"),
        _fk("part_id", "parts"),
        _fk("part_revision_id", "part_revisions"),
        _one_of("relation_type", PartRelation),
    )
    procedure_step_id: Mapped[str]
    part_id: Mapped[str]
    part_revision_id: Mapped[str | None]  # null when the step names a part without a revision
    stated_quantity: Mapped[int | None]  # only when the step gives a number of parts
    stated_serial_from: Mapped[str | None]  # only when the step limits this part to some machines
    relation_type: Mapped[str]
