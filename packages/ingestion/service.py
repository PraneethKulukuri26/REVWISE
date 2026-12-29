"""Accept files and queue them for the worker. Sessions must already be limited to one tenant."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PureWindowsPath
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from packages.contracts.enums import RunState
from packages.domain import models as m
from packages.extraction import EXTRACTOR_VERSION, PARSER_VERSION
from packages.extraction.parsers import check_file
from packages.ingestion.malware import check_for_malware
from packages.ingestion.storage import Storage


def receive_file(
    session: Session,
    storage: Storage,
    tenant_id: str,
    user_id: str,
    filename: str,
    data: bytes,
    declared: dict[str, Any],
) -> tuple[m.DocumentVersion, bool]:
    """Store a new file and queue it. The same bytes twice return the existing file and False."""
    name = "".join(c for c in PureWindowsPath(filename).name if c.isprintable())[-200:]
    check_file(name, data)
    check_for_malware(data)
    digest = hashlib.sha256(data).hexdigest()
    same_bytes = select(m.DocumentVersion).where(m.DocumentVersion.checksum_sha256 == digest)
    if existing := session.scalar(same_bytes):
        return existing, False
    version = m.DocumentVersion(
        tenant_id=tenant_id,
        id=f"dv_{uuid4().hex}",
        source_uri=storage.save_original(tenant_id, data),
        checksum_sha256=digest,
        filename=name,
        size_bytes=len(data),
        declared=declared,
        uploaded_by=user_id,
    )
    try:
        with session.begin_nested():
            session.add(version)
    except IntegrityError:  # someone else uploaded the same bytes at the same moment
        return session.scalars(same_bytes).one(), False
    run = _queue(session, version, user_id)
    detail = {"run_id": run.id, "filename": name, "checksum_sha256": digest}
    session.add(m.audit(tenant_id, user_id, "document.uploaded", version.id, detail))
    session.flush()
    return version, True


def request_reprocess(
    session: Session, version: m.DocumentVersion, user_id: str, declared: dict[str, Any]
) -> tuple[m.ExtractionRun, bool]:
    """Queue another run, or return the one already waiting. Corrections made by hand are kept."""
    waiting = select(m.ExtractionRun).where(
        m.ExtractionRun.document_version_id == version.id, m.ExtractionRun.state == RunState.RECEIVED
    )
    if run := session.scalar(waiting):
        return run, False
    version.declared = version.declared | declared
    latest = _latest(session, version)
    try:
        with session.begin_nested():
            run = _queue(session, version, user_id, latest.corrections if latest else ())
    except IntegrityError:
        return session.scalars(waiting).one(), False
    detail = {"run_id": run.id, "details": declared}
    session.add(m.audit(version.tenant_id, user_id, "document.reread", version.id, detail))
    session.flush()
    return run, True


class CorrectionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Change:
    """A new text for one piece of a scanned page, or for a missing line right below it."""

    page: int
    piece: int
    text: str
    below: bool = False


def correct_text(
    session: Session,
    version: m.DocumentVersion,
    run_id: str,
    user_id: str,
    changes: Sequence[Change],
    note: str,
) -> m.ExtractionRun:
    """Queue a new reading in which the given pieces of text are replaced. The earlier reading is kept.

    Every fact is then derived again from the corrected text, so facts that depend on it cannot be forgotten.
    """
    run = _latest(session, version)
    if run is None or run.id != run_id or run.state not in (RunState.READY, RunState.REVIEW_REQUIRED):
        raise CorrectionError("NOT_THE_LATEST", "This document was read again meanwhile. Reload the page.")
    pages = {
        p.number: p for p in session.scalars(select(m.DocumentPage).where(m.DocumentPage.run_id == run.id))
    }
    corrections, record = list(run.corrections), []
    if len({(c.page, c.piece, c.below) for c in changes}) < len(changes):
        raise CorrectionError("REPEATED", "The same line was given twice.")
    for c in changes:
        page = pages.get(c.page)
        if page is None or not page.pieces or not 0 <= c.piece < len(page.pieces):
            message = "Only text on scanned pages can be corrected. Fix other files and upload them again."
            raise CorrectionError("NOT_A_SCAN", message)
        piece, text = page.pieces[c.piece], " ".join(c.text.split())
        if c.below:
            piece = {"box": _room_below(page, piece, text), "was": "", "text": ""}
        if text == piece["text"]:
            continue
        # A piece may have been corrected before. What was really read there stays on record.
        was = piece.get("was", piece["text"])
        corrections = [x for x in corrections if (x["page"], x["box"]) != (c.page, piece["box"])]
        if text != was:
            corrections.append({"page": c.page, "box": piece["box"], "was": was, "text": text, "by": user_id,
                                "at": datetime.now(UTC).isoformat()})  # fmt: skip
        record.append({"page": c.page, "before": piece["text"], "after": text})
    if not record:
        raise CorrectionError("NOTHING_CHANGED", "Nothing was changed.")
    try:
        with session.begin_nested():
            new = _queue(session, version, user_id, corrections)
    except IntegrityError as error:
        message = "This document is about to be read again. Try again later."
        raise CorrectionError("ALREADY_WAITING", message) from error
    detail = {"run_id": new.id, "from_run_id": run.id, "note": note, "changes": record}
    session.add(m.audit(version.tenant_id, user_id, "document.corrected", version.id, detail))
    session.flush()
    return new


def _room_below(page: m.DocumentPage, piece: dict[str, Any], text: str) -> list[float]:
    x0, y0, _, y1 = piece["box"]
    height = y1 - y0
    right = min(x0 + max(0.55 * height * len(text), height), page.width - 5)
    lower = [
        p["box"][1] for p in page.pieces if p["box"][1] > y1 - 1 and p["box"][0] < right and p["box"][2] > x0
    ]
    room = min([*lower, page.height]) - y1
    if room < height:
        raise CorrectionError("NO_ROOM", "There is no room for a line below this one.")
    # Between two lines it belongs in the middle. In open space the distance matters, because a line that
    # follows closely is read as the continuation of the one above.
    ends = piece["text"].endswith((".", "!", "?", ":"))
    top = y1 + min((0.9 if ends else 0.15) * height, (room - height) / 2)
    return [round(v, 1) for v in (x0, top, right, top + height)]


def _latest(session: Session, version: m.DocumentVersion) -> m.ExtractionRun | None:
    return session.scalar(
        select(m.ExtractionRun)
        .where(m.ExtractionRun.document_version_id == version.id)
        .order_by(m.ExtractionRun.created_at.desc(), m.ExtractionRun.id)
        .limit(1)
    )


def _queue(
    session: Session, version: m.DocumentVersion, user_id: str, corrections: Sequence[dict[str, Any]] = ()
) -> m.ExtractionRun:
    run = m.ExtractionRun(
        tenant_id=version.tenant_id,
        id=f"run_{uuid4().hex}",
        document_version_id=version.id,
        state=RunState.RECEIVED,
        published=False,
        parser_version=PARSER_VERSION,
        extractor_version=EXTRACTOR_VERSION,
        attempts=0,
        requested_by=user_id,
        stages=[],
        findings=[],
        part_references=[],
        corrections=list(corrections),
    )
    session.add(run)
    session.flush()
    return run
