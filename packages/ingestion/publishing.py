"""Decide which documents the rules and search may use.

Sessions must be limited to one tenant. If anything does not fit, the caller's transaction is rolled back and
nothing changes.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import uuid4

from sqlalchemy import Select, delete, insert, select
from sqlalchemy.orm import Session

from packages.contracts.enums import ExtractionMethod, RunState, VersionStatus
from packages.domain import models as m
from packages.domain.discrepancies import check_documents, one_at_a_time, today_for
from packages.domain.facts_loader import load_facts
from packages.domain.records import RECORD_MODELS, Problems, RecordBuilder
from packages.rules.assessment import find_conflicts

# These cannot be waved through with a note, because the resulting records would be wrong or incomplete.
_MUST_BE_FIXED = {
    "TYPE_UNCERTAIN",
    "NO_CLAIMS",
    "VERSION_ALREADY_EXISTS",
    "STATUS_UNKNOWN",
    "READINGS_DISAGREE",
    "SERIALS_UNREADABLE",
    "CORRECTION_LOST",
}


DETAILS = "details"


class PublishError(Exception):
    def __init__(self, code: str, message: str, problems: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.code, self.problems = code, list(problems)


@dataclass(frozen=True)
class Effect:
    """How a change to the published documents affects current conflicts, as "SEAL-204 REVISION"."""

    conflicts_added: list[str]
    conflicts_resolved: list[str]


def values_from_scans(run_id: str) -> Select[tuple[str]]:
    """The claims of a reading that were recognised in a picture."""
    return (
        select(m.EvidenceClaim.id)
        .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
        .where(
            m.DocumentPage.run_id == run_id,
            m.EvidenceClaim.extraction_method == ExtractionMethod.RECOGNISED,
        )
    )


def publish(
    session: Session,
    version: m.DocumentVersion,
    run_id: str,
    user_id: str,
    note: str | None,
    confirmed: Iterable[str] = (),
) -> Effect:
    """Let the rules and search use one reading of a document.

    `confirmed` names every value from a scan that a person compared with its page, and DETAILS for the
    document's own version, status and dates.
    """
    one_at_a_time(session, version.tenant_id)
    run = session.scalars(
        select(m.ExtractionRun)
        .where(m.ExtractionRun.document_version_id == version.id)
        .order_by(m.ExtractionRun.created_at.desc(), m.ExtractionRun.id)
        .limit(1)
    ).one()
    if run.id != run_id:
        raise PublishError("NOT_THE_LATEST", "There is a newer reading of this document. Review that one.")
    if run.published:
        raise PublishError("ALREADY_PUBLISHED", "This reading is already published.")
    if run.state not in (RunState.READY, RunState.REVIEW_REQUIRED):
        raise PublishError("NOT_READ", "The document has not been read successfully.")
    codes = {f["code"] for f in run.findings if f["severity"] == "REVIEW"}
    if blocking := codes & _MUST_BE_FIXED:
        messages = [f["message"] for f in run.findings if f["code"] in blocking]
        raise PublishError("MUST_BE_FIXED", "These findings must be fixed first.", messages)
    scanned = set(session.scalars(values_from_scans(run.id)))
    missing = (scanned | {DETAILS} if scanned else set()) - set(confirmed)
    if missing:
        message = f"Compare every value read from the scan with its page first. {len(missing)} not confirmed."
        raise PublishError("NOT_CONFIRMED", message)
    if codes - {"READ_FROM_SCAN"} and not note:  # that one is settled by confirming the values
        raise PublishError("NOTE_REQUIRED", "This document has open findings. Say why it can be published.")
    if not (version.document_id and version.version_label and version.status):
        raise PublishError("DETAILS_MISSING", "The document's name, version or status is unknown.")
    if version.issued_at is None and version.status != VersionStatus.DRAFT:
        raise PublishError(
            "DETAILS_MISSING", "The issue date is unknown. Reprocess the document with a date."
        )
    same_day = session.scalar(
        select(m.DocumentVersion.version_label)
        .join(m.ExtractionRun, m.ExtractionRun.document_version_id == m.DocumentVersion.id)
        .where(
            m.ExtractionRun.published,
            m.DocumentVersion.id != version.id,
            m.DocumentVersion.document_id == version.document_id,
            m.DocumentVersion.status != VersionStatus.DRAFT,
            m.DocumentVersion.issued_at == version.issued_at,
        )
    )
    if same_day and version.status != VersionStatus.DRAFT:
        raise PublishError(
            "SAME_ISSUE_DATE", f"{same_day} has the same issue date, so neither is the latest."
        )

    def change() -> None:
        for other in session.scalars(
            select(m.ExtractionRun).where(
                m.ExtractionRun.document_version_id == version.id, m.ExtractionRun.published
            )
        ):
            other.published = False
        session.flush()
        run.published = True

    detail = {"run_id": run.id, "note": note, "open_findings": sorted(codes)}
    if scanned:
        detail["confirmed_from_scan"] = sorted(scanned)
    return _apply(session, version, user_id, "document.published", detail, change)


def withdraw(session: Session, version: m.DocumentVersion, user_id: str, note: str) -> Effect:
    """Stop the rules and search from using a document. The file and its claims are kept."""
    one_at_a_time(session, version.tenant_id)
    run = session.scalar(
        select(m.ExtractionRun).where(
            m.ExtractionRun.document_version_id == version.id, m.ExtractionRun.published
        )
    )
    if run is None:
        raise PublishError("NOT_PUBLISHED", "This document is not published.")

    def change() -> None:
        run.published = False

    detail = {"run_id": run.id, "note": note}
    return _apply(session, version, user_id, "document.withdrawn", detail, change)


def _apply(
    session: Session,
    version: m.DocumentVersion,
    user_id: str,
    action: str,
    detail: dict[str, Any],
    change: Callable[[], None],
) -> Effect:
    tenant = session.get_one(m.Tenant, version.tenant_id)
    if "source_authority" not in tenant.config:
        raise PublishError("TENANT_NOT_SET_UP", "No source-authority policy is configured for this tenant.")
    before = _conflicts(session, tenant)
    change()
    session.flush()
    try:
        rebuild_records(session, version.tenant_id)
    except Problems as error:
        message = "The published documents would not fit together."
        raise PublishError("DOES_NOT_FIT", message, error.messages) from error
    after = _conflicts(session, tenant)
    check_documents(session, version.tenant_id)
    effect = Effect(sorted(after - before), sorted(before - after))
    session.add(
        m.AuditEvent(
            tenant_id=version.tenant_id,
            id=f"ae_{uuid4().hex}",
            actor_id=user_id,
            action=action,
            subject_id=version.id,
            detail=detail
            | {"conflicts_added": effect.conflicts_added, "conflicts_resolved": effect.conflicts_resolved},
        )
    )
    session.flush()
    return effect


def _conflicts(session: Session, tenant: m.Tenant) -> set[str]:
    return conflicts_on(session, tenant.id, today_for(tenant))


def conflicts_on(session: Session, tenant_id: str, day: date) -> set[str]:
    facts = load_facts(session, tenant_id)
    return {
        f"{number} {conflict.attribute}"
        for family, number in facts.parts
        for conflict in find_conflicts(facts, family, number, None, day)
    }


def rebuild_records(session: Session, tenant_id: str) -> None:
    """Replace all of the tenant's engineering records with ones built from published claims."""

    def own(model: Any) -> list[Any]:
        return list(session.scalars(select(model).where(model.tenant_id == tenant_id)))

    published = session.execute(
        select(m.EvidenceClaim, m.DocumentPage.document_version_id, m.DocumentPage.number)
        .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
        .join(m.ExtractionRun, m.ExtractionRun.id == m.DocumentPage.run_id)
        .where(m.EvidenceClaim.tenant_id == tenant_id, m.ExtractionRun.published)
    ).all()

    def place(row: Any) -> tuple:
        claim, version_id, page = row
        boxes = claim.locator.get("boxes")
        return version_id, page, claim.locator.get("row", 0), boxes[0][1] if boxes else 0, claim.id

    in_use = {version_id for _, version_id, _ in published}
    records = RecordBuilder(
        tenant_id,
        own(m.ProductFamily),
        own(m.Document),
        [v for v in own(m.DocumentVersion) if v.id in in_use],
        [(version_id, claim) for claim, version_id, _ in sorted(published, key=place)],
    ).build()
    for model in RECORD_MODELS:
        session.execute(
            delete(model).where(model.tenant_id == tenant_id),
            execution_options={"synchronize_session": False},
        )
    for model in reversed(RECORD_MODELS):
        rows = [
            {c.key: getattr(r, c.key) for c in model.__table__.columns} for r in records if type(r) is model
        ]
        if rows:
            session.execute(insert(model.__table__), rows)
    # Forget records read earlier in this session, which may have changed.
    for item in list(session.identity_map.values()):
        if isinstance(item, RECORD_MODELS):
            session.expunge(item)
