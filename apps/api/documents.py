"""Upload files, follow their processing and open the evidence found in them."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from apps.api.auth import allowed
from apps.api.errors import ApiError
from packages.access import Caller
from packages.config import max_upload_bytes
from packages.contracts import documents as c
from packages.contracts.enums import DocumentType, RunState
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.extraction.model import FileRejected
from packages.extraction.parsers import outline
from packages.ingestion.malware import ScannerUnavailable
from packages.ingestion.publishing import PublishError, publish, withdraw
from packages.ingestion.service import (
    Change,
    CorrectionError,
    correct_text,
    receive_file,
    request_reprocess,
)
from packages.ingestion.storage import Storage
from packages.tools.impact import change_impact
from packages.tools.release import release_check
from packages.tools.service import ToolContext, ToolProblem

router = APIRouter(prefix="/api/v1", tags=["documents"])
LongText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=1000)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def _storage(request: Request) -> Storage:
    return request.app.state.storage


class Access:
    """The caller together with a session that can only see the caller's tenant."""

    def __init__(self, caller: Caller, session: Session) -> None:
        self.caller, self.session = caller, session


def _access(permission: str):
    def open_session(
        request: Request, caller: Annotated[Caller, Depends(allowed(permission))]
    ) -> Iterator[Access]:
        with tenant_session(request.app.state.engine, caller.tenant_id) as session:
            yield Access(caller, session)

    # Commit before the response is sent, so the caller can act on it at once.
    return Depends(open_session, scope="function")


Read = Annotated[Access, _access("documents:read")]
Write = Annotated[Access, _access("documents:write")]
Reprocess = Annotated[Access, _access("documents:reprocess")]
Publish = Annotated[Access, _access("documents:publish")]
Files = Annotated[Storage, Depends(_storage)]


class Details(BaseModel):
    """What the user knows about a file that the file may not say itself."""

    model_config = ConfigDict(extra="forbid")
    document_type: DocumentType | None = None
    document_ref: ShortText | None = None
    version_label: ShortText | None = None
    product_family: ShortText | None = None
    issued_at: date | None = None
    effective_at: date | None = None

    def stated(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


@router.post("/documents", status_code=202)
def upload(
    access: Write,
    storage: Files,
    response: Response,
    file: UploadFile,
    document_type: Annotated[DocumentType | None, Form()] = None,
    document_ref: Annotated[ShortText | None, Form()] = None,
    version_label: Annotated[ShortText | None, Form()] = None,
    product_family: Annotated[ShortText | None, Form()] = None,
    issued_at: Annotated[date | None, Form()] = None,
    effective_at: Annotated[date | None, Form()] = None,
) -> c.UploadResult:
    """Store a file and queue it. Uploading the same bytes again returns the existing document."""
    details = Details(
        document_type=document_type,
        document_ref=document_ref,
        version_label=version_label,
        product_family=product_family,
        issued_at=issued_at,
        effective_at=effective_at,
    )
    limit = max_upload_bytes()
    name, data = file.filename or "", file.file.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "TOO_LARGE", f"Files may be at most {limit // 1024**2} MB.")
    tenant_id, user_id, stated = access.caller.tenant_id, access.caller.user_id, details.stated()
    try:
        version, created = receive_file(access.session, storage, tenant_id, user_id, name, data, stated)
    except FileRejected as error:
        raise ApiError(415 if error.code == "UNSUPPORTED_TYPE" else 422, error.code, str(error)) from error
    except ScannerUnavailable as error:
        raise ApiError(503, "SCANNER_UNAVAILABLE", str(error)) from error
    if not created:
        response.status_code = 200
    run = _latest_run(access.session, version.id)
    return c.UploadResult(id=version.id, run_id=run.id, state=run.state, already_uploaded=not created)


@router.get("/documents")
def list_documents(
    access: Read,
    type: DocumentType | None = None,
    state: RunState | None = None,
    published: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> c.DocumentList:
    latest = (
        select(m.ExtractionRun.document_version_id, m.ExtractionRun.state)
        .ext(distinct_on(m.ExtractionRun.document_version_id))
        .order_by(m.ExtractionRun.document_version_id, m.ExtractionRun.created_at.desc(), m.ExtractionRun.id)
        .subquery()
    )
    in_use = exists().where(
        m.ExtractionRun.document_version_id == m.DocumentVersion.id, m.ExtractionRun.published
    )
    query = (
        select(m.DocumentVersion, m.Document, latest.c.state, in_use.label("published"))
        .join(latest, latest.c.document_version_id == m.DocumentVersion.id)
        .outerjoin(m.Document, m.Document.id == m.DocumentVersion.document_id)
    )
    if type:
        query = query.where(m.Document.type == type)
    if state:
        query = query.where(latest.c.state == state)
    if published is not None:
        query = query.where(in_use == published)
    total = access.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = access.session.execute(
        query.order_by(m.DocumentVersion.created_at.desc(), m.DocumentVersion.id).limit(limit).offset(offset)
    )
    return c.DocumentList(items=[c.DocumentSummary(**_summary(*row)) for row in rows], total=total)


@router.get("/documents/{document_id}")
def get_document(access: Read, document_id: str) -> c.DocumentDetail:
    version = _version(access.session, document_id)
    document = access.session.scalar(select(m.Document).where(m.Document.id == version.document_id))
    runs = access.session.scalars(
        select(m.ExtractionRun)
        .where(m.ExtractionRun.document_version_id == version.id)
        .order_by(m.ExtractionRun.created_at.desc(), m.ExtractionRun.id)
    ).all()
    pages = select(m.DocumentPage.id).where(m.DocumentPage.run_id == runs[0].id)
    counts = {
        "page_count": access.session.scalar(select(func.count()).select_from(pages.subquery())),
        "claim_count": access.session.scalar(
            select(func.count()).select_from(m.EvidenceClaim).where(m.EvidenceClaim.page_id.in_(pages))
        ),
    }
    own = {name: getattr(runs[0], name) for name in c.RunDetail.model_fields if name not in counts}
    return c.DocumentDetail(
        **_summary(version, document, runs[0].state, any(r.published for r in runs)),
        declared=version.declared,
        latest_run=c.RunDetail(**own, **counts),
        runs=[c.RunSummary.model_validate(r) for r in runs],
    )


@router.post("/documents/{document_id}/reprocess", status_code=202)
def reprocess(access: Reprocess, document_id: str, details: Details | None = None) -> c.ReprocessResult:
    """Read the file again. Use the details to confirm the type or supply a missing date."""
    version = _version(access.session, document_id)
    stated = details.stated() if details else {}
    run, created = request_reprocess(access.session, version, access.caller.user_id, stated)
    if not created and stated:
        raise ApiError(409, "ALREADY_WAITING", "This document is about to be processed. Try again later.")
    return c.ReprocessResult(run_id=run.id, state=run.state, already_waiting=not created)


class TextChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: Annotated[int, Field(ge=1)]
    piece: Annotated[int, Field(ge=0)]  # its place in the page's list of pieces
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^[^\x00-\x1f]*$")]
    below: bool = False  # true: a missing line right below that piece


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str  # the reading that was corrected
    changes: Annotated[list[TextChange], Field(min_length=1, max_length=200)]
    note: LongText


@router.post("/documents/{document_id}/corrections", status_code=202)
def correct(access: Reprocess, document_id: str, body: CorrectionRequest) -> c.ReprocessResult:
    """Correct the text of scanned pages. The document is then read again with the corrected text."""
    version = _version(access.session, document_id)
    changes = [Change(**x.model_dump()) for x in body.changes]
    try:
        run = correct_text(access.session, version, body.run_id, access.caller.user_id, changes, body.note)
    except CorrectionError as error:
        raise ApiError(409, error.code, str(error)) from error
    return c.ReprocessResult(run_id=run.id, state=run.state, already_waiting=False)


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str  # the reading that was reviewed, so that a newer one is never published unseen
    note: LongText | None = None
    confirmed: Annotated[list[str], Field(max_length=20_000)] = []  # values from scans, checked by a person


class WithdrawRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: LongText


@router.post("/documents/{document_id}/publish")
def publish_document(access: Publish, document_id: str, body: PublishRequest) -> c.PublishResult:
    """Let the rules and search use this document. Reports which conflicts that causes or resolves."""
    version = _version(access.session, document_id)
    with _refusals():
        effect = publish(
            access.session, version, body.run_id, access.caller.user_id, body.note, body.confirmed
        )
    return c.PublishResult(published=True, **vars(effect))


@router.post("/documents/{document_id}/withdraw")
def withdraw_document(access: Publish, document_id: str, body: WithdrawRequest) -> c.PublishResult:
    """Stop using this document. The file and everything read from it are kept."""
    version = _version(access.session, document_id)
    with _refusals():
        effect = withdraw(access.session, version, access.caller.user_id, body.note)
    return c.PublishResult(published=False, **vars(effect))


@router.get("/documents/{document_id}/history")
def get_history(access: Read, document_id: str) -> list[c.HistoryEntry]:
    version = _version(access.session, document_id)
    events = access.session.scalars(
        select(m.AuditEvent)
        .where(m.AuditEvent.subject_id == version.id)
        .order_by(m.AuditEvent.created_at, m.AuditEvent.id)
    )
    return [c.HistoryEntry.model_validate(e) for e in events]


@router.get("/documents/{document_id}/impact")
def get_impact(
    request: Request, caller: Annotated[Caller, Depends(allowed("documents:read"))], document_id: str
) -> dict[str, Any]:
    """What a published change notice affects: machines, procedures, catalog and BOM entries."""
    try:
        return change_impact(ToolContext(request.app.state.engine, None, caller), document_id)
    except ToolProblem as problem:
        raise ApiError(403 if problem.code == "FORBIDDEN" else 404, problem.code, str(problem)) from problem


@router.get("/documents/{document_id}/release-check")
def get_release_check(
    request: Request, caller: Annotated[Caller, Depends(allowed("documents:read"))], document_id: str
) -> dict[str, Any]:
    """For a change notice: what would be wrong if it came into force as written. Changes nothing."""
    try:
        return release_check(ToolContext(request.app.state.engine, None, caller), document_id)
    except ToolProblem as problem:
        status = {"FORBIDDEN": 403, "INVALID_ARGUMENT": 409}.get(problem.code, 404)
        raise ApiError(status, problem.code, str(problem)) from problem


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except PublishError as error:
        raise ApiError(409, error.code, str(error), error.problems) from error


@router.get("/documents/{document_id}/evidence")
def list_evidence(access: Read, document_id: str, run_id: str | None = None) -> list[c.Evidence]:
    run = _run(access.session, _version(access.session, document_id), run_id)
    return _evidence(access.session, m.DocumentPage.run_id == run.id)


@router.get("/documents/{document_id}/pages/{number}")
def get_page(
    access: Read, storage: Files, document_id: str, number: int, run_id: str | None = None
) -> c.PageDetail:
    run, page = _page(access.session, document_id, number, run_id)
    return c.PageDetail(
        document_id=document_id,
        run_id=run.id,
        number=page.number,
        sheet_name=page.sheet_name,
        width=page.width,
        height=page.height,
        text=page.extracted_text,
        rows=page.rows,
        pieces=page.pieces,
        has_image=storage.read_image(access.caller.tenant_id, run.id, number) is not None,
        evidence=_evidence(access.session, m.EvidenceClaim.page_id == page.id),
    )


@router.get("/documents/{document_id}/pages/{number}/image", response_class=Response)
def get_page_image(
    access: Read,
    storage: Files,
    document_id: str,
    number: int,
    run_id: str | None = None,
    evidence_id: str | None = None,
) -> Response:
    """The page as a picture, with one piece of evidence framed if asked for."""
    run, page = _page(access.session, document_id, number, run_id)
    png = storage.read_image(access.caller.tenant_id, run.id, number)
    if png is None:
        raise ApiError(404, "NOT_FOUND", "There is no picture of this page.")
    if evidence_id:
        claim = access.session.scalar(
            select(m.EvidenceClaim).where(
                m.EvidenceClaim.id == evidence_id, m.EvidenceClaim.page_id == page.id
            )
        )
        if claim is None or not claim.locator.get("boxes"):
            raise ApiError(404, "NOT_FOUND", "This evidence is not on this page.")
        png = outline(png, page.width, claim.locator["boxes"])
    return _picture(png)


@router.get("/evidence/{evidence_id}")
def get_evidence(access: Read, evidence_id: str) -> c.Evidence:
    found = _evidence(access.session, m.EvidenceClaim.id == evidence_id)
    if not found:
        raise _not_found()
    return found[0]


@router.get("/evidence/{evidence_id}/context")
def get_evidence_context(access: Read, storage: Files, evidence_id: str) -> c.EvidenceContext:
    """Everything needed to show a claim or a passage in its place, from the very reading it came from."""
    item, page, version, document = _source(access.session, evidence_id)
    row = item.locator.get("row")
    return c.EvidenceContext(
        id=item.id,
        quote=item.quote,
        document_id=version.id,
        title=document.title if document else version.filename,
        version_label=version.version_label,
        status=version.status,
        issued_at=version.issued_at,
        page=page.number,
        sheet_name=page.sheet_name,
        row=row,
        rows=_nearby(page.rows, row),
        has_image=storage.read_image(access.caller.tenant_id, page.run_id, page.number) is not None,
    )


@router.get("/evidence/{evidence_id}/image", response_class=Response)
def get_evidence_image(access: Read, storage: Files, evidence_id: str) -> Response:
    """The page with this claim or passage framed."""
    item, page, _, _ = _source(access.session, evidence_id)
    png = storage.read_image(access.caller.tenant_id, page.run_id, page.number)
    if png is None:
        raise ApiError(404, "NOT_FOUND", "There is no picture of this page.")
    if page.width and (boxes := _boxes(access.session, item)):
        png = outline(png, page.width, boxes)
    return _picture(png)


# --- queries -------------------------------------------------------------------------------------
# These need no tenant condition: the session only sees the caller's tenant.


def _picture(png: bytes) -> Response:
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    return Response(png, media_type="image/png", headers=headers)


def _source(session: Session, evidence_id: str) -> tuple[Any, m.DocumentPage, m.DocumentVersion, Any]:
    """An answer may cite a claim or a passage, so accept the id of either."""
    for model in (m.EvidenceClaim, m.EvidenceChunk):
        found = session.execute(
            select(model, m.DocumentPage, m.DocumentVersion, m.Document)
            .join(m.DocumentPage, m.DocumentPage.id == model.page_id)
            .join(m.DocumentVersion, m.DocumentVersion.id == m.DocumentPage.document_version_id)
            .outerjoin(m.Document, m.Document.id == m.DocumentVersion.document_id)
            .where(model.id == evidence_id)
        ).one_or_none()
        if found:
            return tuple(found)
    raise _not_found()


def _boxes(session: Session, item: Any) -> list[list[float]]:
    """Hand-written claims do not store their position, but the passage they are part of does."""
    if item.locator.get("boxes") or isinstance(item, m.EvidenceChunk):
        return item.locator.get("boxes") or []
    passages = session.scalars(
        select(m.EvidenceChunk)
        .where(m.EvidenceChunk.page_id == item.page_id, m.EvidenceChunk.evidence_ids.contains([item.id]))
        .order_by(m.EvidenceChunk.position)
    )
    return next((p.locator["boxes"] for p in passages if p.locator.get("boxes")), [])


def _nearby(rows: list[Any] | None, row: int | None, around: int = 12) -> list[Any] | None:
    """The heading rows of a sheet and those around the cited one."""
    if rows is None or row is None:
        return rows and rows[: 2 * around]
    return [r for i, r in enumerate(rows) if i < 3 or abs(r[0] - row) <= around]


def _not_found() -> ApiError:
    """The same answer whether something does not exist or belongs to another tenant."""
    return ApiError(404, "NOT_FOUND", "Not found.")


def _version(session: Session, document_id: str) -> m.DocumentVersion:
    version = session.scalar(select(m.DocumentVersion).where(m.DocumentVersion.id == document_id))
    if version is None:
        raise _not_found()
    return version


def _latest_run(session: Session, version_id: str) -> m.ExtractionRun:
    return session.scalars(
        select(m.ExtractionRun)
        .where(m.ExtractionRun.document_version_id == version_id)
        .order_by(m.ExtractionRun.created_at.desc(), m.ExtractionRun.id)
        .limit(1)
    ).one()


def _run(session: Session, version: m.DocumentVersion, run_id: str | None) -> m.ExtractionRun:
    if run_id is None:
        return _latest_run(session, version.id)
    run = session.scalar(
        select(m.ExtractionRun).where(
            m.ExtractionRun.id == run_id, m.ExtractionRun.document_version_id == version.id
        )
    )
    if run is None:
        raise _not_found()
    return run


def _page(
    session: Session, document_id: str, number: int, run_id: str | None
) -> tuple[m.ExtractionRun, m.DocumentPage]:
    run = _run(session, _version(session, document_id), run_id)
    page = session.scalar(
        select(m.DocumentPage).where(m.DocumentPage.run_id == run.id, m.DocumentPage.number == number)
    )
    if page is None:
        raise _not_found()
    return run, page


def _evidence(session: Session, condition: Any) -> list[c.Evidence]:
    rows = session.execute(
        select(m.EvidenceClaim, m.DocumentPage)
        .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
        .where(condition)
    ).all()
    result = [
        c.Evidence(
            **{name: getattr(claim, name) for name in c.Evidence.model_fields if hasattr(claim, name)},
            document_id=page.document_version_id,
            run_id=page.run_id,
            page=page.number,
            sheet_name=page.sheet_name,
        )
        for claim, page in rows
    ]

    def position(e: c.Evidence) -> tuple:
        boxes = e.locator.get("boxes")
        return e.page, e.locator.get("row", 0), boxes[0][1] if boxes else 0, e.id

    return sorted(result, key=position)


def _summary(
    version: m.DocumentVersion, document: m.Document | None, state: str, published: bool
) -> dict[str, Any]:
    own = {n: getattr(version, n) for n in c.DocumentSummary.model_fields if hasattr(version, n)}
    return own | {
        "type": document.type if document else None,
        "title": document.title if document else None,
        "state": state,
        "published": published,
    }
