"""Read one queued file: parse, classify, extract, match parts and compare with the previous run."""

import hashlib
import logging
from collections import Counter
from dataclasses import asdict
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.contracts.enums import DocumentType, RunState, VersionStatus
from packages.domain import models as m
from packages.extraction.extractors import extract, mentions
from packages.extraction.model import Declared, Extraction, FileRejected, Finding, Metadata, Page
from packages.extraction.parsers import parse, render_pages
from packages.ingestion.compare import compare_claims
from packages.ingestion.storage import Storage
from packages.retrieval.embedding import Embedder
from packages.retrieval.index import index_run

log = logging.getLogger(__name__)
_SUCCESSFUL = (RunState.READY, RunState.REVIEW_REQUIRED)
_AUTHORITY = {
    DocumentType.ENGINEERING_CHANGE_NOTICE: "APPROVED_ECN",
    DocumentType.SERVICE_MANUAL: "RELEASED_MANUAL",
    DocumentType.PARTS_CATALOG: "CATALOG_EXPORT",
    DocumentType.BOM_EXPORT: "BOM_EXPORT",
    DocumentType.PART_MASTER: "PART_MASTER",
    DocumentType.MACHINE_REGISTER: "MACHINE_REGISTER",
}


def process(
    session: Session, storage: Storage, run: m.ExtractionRun, embedder: Embedder | None = None
) -> None:
    """Always leaves the run in a final state. A failed run leaves no pages or claims behind."""
    version = session.get_one(m.DocumentVersion, (run.tenant_id, run.document_version_id))
    stages: list[dict[str, str]] = []
    try:
        with session.begin_nested():
            findings = _process(session, storage, run, version, stages, embedder)
    except FileRejected as error:
        run.state, run.error_code, run.error_message = RunState.PROCESSING_ERROR, error.code, str(error)
    except Exception:
        log.exception("processing failed", extra={"run_id": run.id})
        run.state, run.error_code = RunState.PROCESSING_ERROR, "INTERNAL_ERROR"
        run.error_message = "Processing failed unexpectedly. You can try again."
    else:
        run.findings = [asdict(f) for f in findings]
        review = any(f.severity == "REVIEW" for f in findings)
        run.state = RunState.REVIEW_REQUIRED if review else RunState.READY
    run.stages = stages
    run.finished_at = datetime.now(UTC)
    session.flush()


def _process(
    session: Session,
    storage: Storage,
    run: m.ExtractionRun,
    version: m.DocumentVersion,
    stages: list,
    embedder: Embedder | None,
) -> list[Finding]:
    def done(stage: str) -> None:
        stages.append({"stage": stage, "at": datetime.now(UTC).isoformat()})

    data = storage.read_original(version.source_uri)
    if hashlib.sha256(data).hexdigest() != version.checksum_sha256:
        raise FileRejected("STORED_FILE_CHANGED", "The stored file no longer matches its checksum.")
    done("VERIFIED")

    pages, findings = parse(version.filename, data, run.corrections)
    page_ids = {p.number: f"pg_{run.id}_{p.number}" for p in pages}
    session.add_all(_page_record(run, page_ids[p.number], p) for p in pages)
    session.flush()
    if version.filename.lower().endswith(".pdf"):
        for number, png in enumerate(render_pages(data), 1):
            storage.save_image(run.tenant_id, run.id, number, png)
    done("PARSED")

    result = extract(version.filename, pages, _declared(version.declared))
    findings += result.findings
    if result.metadata.document_type:
        done("CLASSIFIED")
    claims = [
        m.EvidenceClaim(
            tenant_id=run.tenant_id,
            id=f"ev_{uuid4().hex}",
            page_id=page_ids[c.page],
            locator=c.locator,
            quote=c.quote,
            subject_type=c.subject_type,
            subject_key=c.subject_key,
            predicate=c.predicate,
            object=c.object,
            confidence=c.confidence,
            extraction_method=c.method,
            extractor_version=run.extractor_version,
        )
        for c in result.claims
    ]
    session.add_all(claims)
    session.flush()
    done("EXTRACTED")

    published = session.scalar(
        select(m.ExtractionRun).where(
            m.ExtractionRun.document_version_id == version.id, m.ExtractionRun.published
        )
    )
    if published is None and result.metadata.document_type:
        findings += _file_under_document(session, version, result.metadata)
    elif published is not None:
        findings += _compare_details(version, result.metadata)
    run.part_references, unmatched = _match_parts(session, run, result)
    findings += unmatched
    findings += _compare(session, run, claims)
    done("RECONCILED")
    findings += index_run(session, run, pages, claims, result.metadata, embedder)
    done("INDEXED")
    return findings


def _page_record(run: m.ExtractionRun, id: str, page: Page) -> m.DocumentPage:
    return m.DocumentPage(
        tenant_id=run.tenant_id,
        id=id,
        document_version_id=run.document_version_id,
        run_id=run.id,
        number=page.number,
        sheet_name=page.sheet_name,
        width=page.width,
        height=page.height,
        rows=[[number, list(cells)] for number, cells in page.rows] or None,
        pieces=list(page.pieces) or None,
        extracted_text=page.text,
        content_hash=hashlib.sha256(page.text.encode()).hexdigest(),
    )


def _declared(values: dict[str, Any]) -> Declared:
    days = {k: date.fromisoformat(values[k]) for k in ("issued_at", "effective_at") if values.get(k)}
    kind = {"document_type": DocumentType(values["document_type"])} if values.get("document_type") else {}
    return Declared(
        document_ref=values.get("document_ref"),
        version_label=values.get("version_label"),
        product_family=values.get("product_family"),
        **days,
        **kind,
    )


def _compare_details(version: m.DocumentVersion, meta: Metadata) -> list[Finding]:
    """The details of a published version are fixed, so only report what would be different."""
    names = ("version_label", "status", "issued_at", "effective_at", "product_family")
    different = [n for n in names if getattr(meta, n) is not None and getattr(meta, n) != getattr(version, n)]
    if not different:
        return []
    message = f"Now read differently: {', '.join(different)}. Withdraw it and reprocess to change this."
    return [Finding("DETAILS_CHANGED", message)]


def _file_under_document(session: Session, version: m.DocumentVersion, meta: Metadata) -> list[Finding]:
    """Record what the file is and attach it to its document, creating the document if it is new."""
    version.status = meta.status
    version.issued_at, version.effective_at = meta.issued_at, meta.effective_at
    version.product_family = meta.product_family
    draft_manual = meta.document_type is DocumentType.SERVICE_MANUAL and meta.status is VersionStatus.DRAFT
    version.authority_class = "DRAFT_MANUAL" if draft_manual else _AUTHORITY[meta.document_type]
    version.document_id = version.version_label = None
    session.flush()
    if meta.document_ref is None:
        return []
    document = session.scalar(
        select(m.Document).where(
            m.Document.type == meta.document_type, m.Document.document_ref == meta.document_ref
        )
    )
    if document is None:
        document = m.Document(
            tenant_id=version.tenant_id,
            id=f"doc_{uuid4().hex}",
            type=meta.document_type,
            document_ref=meta.document_ref,
            title=meta.title or meta.document_ref,
        )
        session.add(document)
        session.flush()
    taken = meta.version_label and session.scalar(
        select(m.DocumentVersion.id).where(
            m.DocumentVersion.document_id == document.id,
            m.DocumentVersion.version_label == meta.version_label,
        )
    )
    version.document_id = document.id
    if taken:
        message = f"{meta.document_ref} {meta.version_label} already exists with different contents."
        return [Finding("VERSION_ALREADY_EXISTS", message)]
    version.version_label = meta.version_label
    session.flush()
    return []


def _match_parts(
    session: Session, run: m.ExtractionRun, result: Extraction
) -> tuple[list[dict[str, Any]], list[Finding]]:
    """Check every part and revision named in the file against the part records."""
    used = Counter(mention for claim in result.claims for mention in mentions(claim))
    if not used or result.metadata.document_type is DocumentType.PART_MASTER:
        return [], []
    known: dict[str, set[str]] = {}
    recorded = session.execute(
        select(m.Part.part_number, m.PartRevision.revision_code).join(
            m.PartRevision, m.PartRevision.part_id == m.Part.id
        )
    )
    uploaded = session.execute(
        select(m.EvidenceClaim.subject_key, m.EvidenceClaim.object["revision"].astext)
        .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
        .join(m.ExtractionRun, m.ExtractionRun.id == m.DocumentPage.run_id)
        .where(m.EvidenceClaim.predicate == "HAS_REVISION", m.ExtractionRun.state.in_(_SUCCESSFUL))
    )
    for part, revision in [*recorded, *uploaded]:
        known.setdefault(part, set()).add(revision)

    references, unmatched = [], []
    for (part, revision), count in sorted(used.items(), key=lambda x: (x[0][0], x[0][1] or "")):
        if part not in known:
            status = "UNKNOWN_PART"
        elif revision is not None and revision not in known[part]:
            status = "UNKNOWN_REVISION"
        else:
            status = "MATCHED"
        references.append({"part": part, "revision": revision, "status": status, "claims": count})
        if status != "MATCHED":
            unmatched.append(f"{part} {revision}" if revision else part)
    if not unmatched:
        return references, []
    message = f"Not in the part records: {', '.join(unmatched[:20])}."
    return references, [Finding("PART_NOT_RECORDED", message)]


def _compare(session: Session, run: m.ExtractionRun, claims: list[m.EvidenceClaim]) -> list[Finding]:
    """Report differences from the published run or, if there is none, from the latest earlier run."""
    earlier = session.scalar(
        select(m.ExtractionRun)
        .where(
            m.ExtractionRun.document_version_id == run.document_version_id,
            m.ExtractionRun.id != run.id,
            m.ExtractionRun.state.in_(_SUCCESSFUL),
        )
        .order_by(m.ExtractionRun.published.desc(), m.ExtractionRun.created_at.desc())
        .limit(1)
    )
    if earlier is None:
        return []
    before = session.scalars(
        select(m.EvidenceClaim)
        .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
        .where(m.DocumentPage.run_id == earlier.id)
    )
    difference = compare_claims(before, claims)
    run.comparison = {"with_run": earlier.id, "with_published": earlier.published, **difference}
    if earlier.published and any(difference.values()):
        message = "The results differ from the claims now in use, which were left unchanged."
        return [Finding("DIFFERS_FROM_PUBLISHED", message)]
    return []
