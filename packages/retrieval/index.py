"""Store the passages of a file so that they can be searched, and page images if there are none.

    uv run python -m packages.retrieval.index

rebuilds the passages of every document that has been read, for example after changing the model.
"""

import logging
from collections.abc import Iterable
from uuid import uuid4

from sqlalchemy import Engine, create_engine, delete, insert, select
from sqlalchemy.orm import Session

from packages.config import database_url, model_dir, storage_dir
from packages.contracts.enums import RunState
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.extraction.model import Finding, Metadata, Page, Severity
from packages.extraction.parsers import parse, render_pages
from packages.ingestion.storage import Storage
from packages.retrieval.embedding import Embedder, LocalEmbedder
from packages.retrieval.passages import SourceClaim, build_passages

log = logging.getLogger(__name__)


def index_run(
    session: Session,
    run: m.ExtractionRun,
    pages: list[Page],
    claims: Iterable[m.EvidenceClaim],
    meta: Metadata,
    embedder: Embedder | None,
) -> list[Finding]:
    page_ids = {
        number: id
        for id, number in session.execute(
            select(m.DocumentPage.id, m.DocumentPage.number).where(
                m.DocumentPage.tenant_id == run.tenant_id, m.DocumentPage.run_id == run.id
            )
        )
    }
    numbers = {id: number for number, id in page_ids.items()}
    title = " ".join(filter(None, [meta.title or "Unidentified document", meta.version_label]))
    sources = [
        SourceClaim(
            c.id,
            numbers[c.page_id],
            c.locator,
            c.quote,
            {c.subject_type.capitalize(): c.subject_key} | c.object,
        )
        for c in claims
    ]
    passages = build_passages(pages, sources, title)
    vectors, findings = _embed([p.search_text for p in passages], embedder)
    session.execute(
        delete(m.EvidenceChunk).where(
            m.EvidenceChunk.tenant_id == run.tenant_id, m.EvidenceChunk.run_id == run.id
        )
    )
    rows = [
        {
            "tenant_id": run.tenant_id,
            "id": f"ch_{uuid4().hex}",
            "run_id": run.id,
            "page_id": page_ids[p.page],
            "position": position,
            "locator": p.locator,
            "quote": p.quote,
            "search_text": p.search_text,
            "identifiers": list(p.identifiers),
            "evidence_ids": list(p.evidence_ids),
            "embedding": vector,
            "embedding_model": embedder.name if embedder and vector is not None else None,
        }
        for position, (p, vector) in enumerate(zip(passages, vectors, strict=True))
    ]
    if rows:
        session.execute(insert(m.EvidenceChunk), rows)
    return findings


def _embed(texts: list[str], embedder: Embedder | None) -> tuple[list, list[Finding]]:
    if embedder is not None:
        try:
            return embedder.passages(texts), []
        except Exception:
            log.exception("embedding failed")
    message = "The language model was not available, so this document can only be found by its exact words."
    return [None] * len(texts), [Finding("INDEXED_WITHOUT_MODEL", message, Severity.INFO)]


def reindex(
    engine: Engine, storage: Storage, embedder: Embedder | None, only_tenant: str | None = None
) -> int:
    """Rebuild the passages of every successful run. Claims and records are not changed."""
    successful = m.ExtractionRun.state.in_((RunState.READY, RunState.REVIEW_REQUIRED))
    query = select(m.ExtractionRun.tenant_id, m.ExtractionRun.id).where(successful)
    if only_tenant:
        query = query.where(m.ExtractionRun.tenant_id == only_tenant)
    with Session(engine) as session:
        runs = session.execute(query).all()
    for tenant_id, run_id in runs:
        with tenant_session(engine, tenant_id) as session:
            run = session.get_one(m.ExtractionRun, (tenant_id, run_id))
            version = session.get_one(m.DocumentVersion, (tenant_id, run.document_version_id))
            document = version.document_id and session.get(m.Document, (tenant_id, version.document_id))
            meta = Metadata(
                document_type=document.type if document else None,
                title=document.title if document else None,
                version_label=version.version_label,
            )
            original = storage.read_original(version.source_uri)
            pages, _ = parse(version.filename, original)
            # Seeded files never went through the worker, so their page images are made here.
            if version.filename.lower().endswith(".pdf") and not storage.read_image(tenant_id, run_id, 1):
                for number, png in enumerate(render_pages(original), 1):
                    storage.save_image(tenant_id, run_id, number, png)
            claims = session.scalars(
                select(m.EvidenceClaim)
                .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
                .where(m.DocumentPage.run_id == run.id)
                .order_by(m.EvidenceClaim.id)
            ).all()
            index_run(session, run, pages, claims, meta, embedder)
    return len(runs)


def main() -> None:
    count = reindex(create_engine(database_url()), Storage(storage_dir()), LocalEmbedder(model_dir()))
    print(f"indexed {count} documents")


if __name__ == "__main__":
    main()
