"""Closed vocabularies shared by the schema, the rules and the evaluation set."""

from enum import StrEnum


class AnswerStatus(StrEnum):
    CONFIRMED = "CONFIRMED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    PROCESSING_ERROR = "PROCESSING_ERROR"


class Applicability(StrEnum):
    APPLICABLE = "APPLICABLE"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNKNOWN = "UNKNOWN"


class DocumentType(StrEnum):
    ENGINEERING_CHANGE_NOTICE = "ENGINEERING_CHANGE_NOTICE"
    SERVICE_MANUAL = "SERVICE_MANUAL"
    PARTS_CATALOG = "PARTS_CATALOG"
    BOM_EXPORT = "BOM_EXPORT"
    PART_MASTER = "PART_MASTER"
    MACHINE_REGISTER = "MACHINE_REGISTER"


class VersionStatus(StrEnum):
    DRAFT = "DRAFT"
    RELEASED = "RELEASED"
    SUPERSEDED = "SUPERSEDED"


class RunState(StrEnum):
    RECEIVED = "RECEIVED"  # waiting for the worker
    READY = "READY"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    PROCESSING_ERROR = "PROCESSING_ERROR"


class InvestigationState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"  # the outcome is in the answer's status
    FAILED = "FAILED"


class BenchmarkState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ReviewState(StrEnum):
    PENDING = "PENDING"
    NEEDS_INFO = "NEEDS_INFO"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class Priority(StrEnum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"


class DraftKind(StrEnum):
    IMPACT_REPORT = "IMPACT_REPORT"
    DEALER_NOTIFICATION = "DEALER_NOTIFICATION"
    SLACK_MESSAGE = "SLACK_MESSAGE"


class DeliveryState(StrEnum):
    SENDING = "SENDING"
    SENT = "SENT"
    FAILED = "FAILED"  # certainly not delivered
    UNKNOWN = "UNKNOWN"  # may have been delivered


class Role(StrEnum):
    VIEWER = "VIEWER"
    ENGINEER = "ENGINEER"
    ADMIN = "ADMIN"


class LifecycleStatus(StrEnum):
    IN_REVIEW = "IN_REVIEW"
    RELEASED = "RELEASED"
    RESTRICTED = "RESTRICTED"  # still valid, but only for part of the installed base
    OBSOLETE = "OBSOLETE"


class ExtractionMethod(StrEnum):
    CURATED = "CURATED"  # written by hand from the source page
    TABULAR = "TABULAR"  # read directly from a spreadsheet row
    PATTERN = "PATTERN"  # fixed-format text, such as "Step 3."
    RECOGNISED = "RECOGNISED"  # the same, but from a scanned page


class PartRelation(StrEnum):
    INSTALLS = "INSTALLS"
    REMOVES = "REMOVES"
    REFERENCES = "REFERENCES"
