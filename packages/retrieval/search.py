"""Find passages in published documents by identifier, by words and by meaning.

The session must already be limited to one tenant; Postgres then hides everything else.
"""

import logging
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import Text, case, cast, desc, func, select
from sqlalchemy.dialects.postgresql import REGCONFIG, TSQUERY
from sqlalchemy.orm import Session

from packages.contracts.enums import DocumentType
from packages.domain import models as m
from packages.domain.facts_loader import load_sources
from packages.retrieval.embedding import Embedder
from packages.retrieval.passages import identifiers
from packages.rules.assessment import current_sources

log = logging.getLogger(__name__)
CANDIDATES = 40
MAX_RESULTS = 20
MAX_QUERY = 500
ALL_CHANNELS = ("identifier", "words", "meaning")
_K = 60  # the usual constant for reciprocal rank fusion
_NOT_CURRENT = 0.5  # older and draft versions stay findable, but below equally good current ones


@dataclass(frozen=True)
class Hit:
    passage_id: str
    evidence_ids: tuple[str, ...]
    document_id: str
    run_id: str
    document_type: str
    title: str
    version_label: str
    standing: str  # CURRENT, or why it is not
    page: int
    sheet_name: str | None
    locator: dict[str, Any]
    quote: str
    matched_identifiers: tuple[str, ...]
    channels: tuple[str, ...]
    score: float


@dataclass(frozen=True)
class SearchResult:
    hits: tuple[Hit, ...]
    warnings: tuple[str, ...] = field(default=())


def search(
    session: Session,
    tenant_id: str,
    query: str,
    as_of: date,
    embedder: Embedder | None,
    *,
    document_types: Collection[DocumentType] = (),
    part_number: str | None = None,
    documents: Collection[str] = (),
    top_k: int = 5,
    channels: Collection[str] = ALL_CHANNELS,
) -> SearchResult:
    """`documents` limits the search to these document versions, however old they are."""
    query = query[:MAX_QUERY]
    wanted, warnings = identifiers(query), []

    chunk, version = m.EvidenceChunk, m.DocumentVersion

    def candidates(condition: Any, *order: Any) -> list[str]:
        statement = (
            select(chunk.id)
            .join(m.ExtractionRun, m.ExtractionRun.id == chunk.run_id)
            .join(version, version.id == m.ExtractionRun.document_version_id)
            .join(m.Document, m.Document.id == version.document_id)
            .where(chunk.tenant_id == tenant_id, m.ExtractionRun.published, condition)
        )
        if document_types:
            statement = statement.where(m.Document.type.in_(document_types))
        if documents:
            statement = statement.where(version.id.in_(documents))
        if part_number:
            statement = statement.where(chunk.identifiers.contains([part_number.upper()]))
        # The last two make the order of equally good passages predictable.
        statement = statement.order_by(*order, version.id, chunk.position).limit(CANDIDATES)
        return list(session.scalars(statement))

    # Any of the words may match; the ranking favours passages that contain more of them.
    all_words = func.plainto_tsquery(cast("english", REGCONFIG), query)
    any_word = cast(func.replace(cast(all_words, Text), "&", "|"), TSQUERY)
    word_rank = func.ts_rank_cd(chunk.search_vector, any_word, 1).desc()

    ranked: dict[str, list[str]] = {}
    if "identifier" in channels and wanted:
        shared = sum(case((chunk.identifiers.contains([name]), 1), else_=0) for name in wanted)
        ranked["identifier"] = candidates(chunk.identifiers.overlap(list(wanted)), desc(shared), word_rank)
    if "words" in channels:
        ranked["words"] = candidates(chunk.search_vector.op("@@")(any_word), word_rank)
    if "meaning" in channels:
        try:
            if embedder is None:
                raise RuntimeError("no embedding model is configured")
            wanted_vector = embedder.query(query)
        except Exception:
            log.exception("search by meaning failed")
            warnings.append("Search by meaning was not available. Results match exact words only.")
        else:
            near = chunk.embedding.cosine_distance(wanted_vector)
            ranked["meaning"] = candidates(chunk.embedding_model == embedder.name, near)

    scores: dict[str, float] = {}
    for ids in ranked.values():
        for position, id in enumerate(ids, 1):
            scores[id] = scores.get(id, 0) + 1 / (_K + position)
    if not scores:
        return SearchResult((), tuple(warnings))

    facts = load_sources(session, tenant_id)
    standing = current_sources(facts, as_of)
    rows = session.execute(
        select(m.EvidenceChunk, m.DocumentPage, m.DocumentVersion, m.Document)
        .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceChunk.page_id)
        .join(m.DocumentVersion, m.DocumentVersion.id == m.DocumentPage.document_version_id)
        .join(m.Document, m.Document.id == m.DocumentVersion.document_id)
        .where(m.EvidenceChunk.tenant_id == tenant_id, m.EvidenceChunk.id.in_(scores))
    )
    hits = []
    for found, page, file, document in rows:
        reason = standing.get(file.id, "replaced by a newer version, or not issued yet")
        matched = tuple(i for i in wanted if i in found.identifiers)
        # Prefer passages that match all the names in the question over those that match some.
        score = scores[found.id] * (1 + len(matched) / len(wanted) if wanted else 1)
        if reason and not documents and not _asked_for(file, query):
            score *= _NOT_CURRENT
        hits.append(
            Hit(
                passage_id=found.id,
                evidence_ids=tuple(found.evidence_ids),
                document_id=file.id,
                run_id=found.run_id,
                document_type=document.type,
                title=document.title,
                version_label=file.version_label,
                standing=reason or "CURRENT",
                page=page.number,
                sheet_name=page.sheet_name,
                locator=found.locator,
                quote=found.quote,
                matched_identifiers=matched,
                channels=tuple(name for name, ids in ranked.items() if found.id in ids),
                score=score,
            )
        )
    hits.sort(key=lambda h: (-h.score, h.document_id, h.page, h.passage_id))
    return SearchResult(tuple(hits[: min(top_k, MAX_RESULTS)]), tuple(warnings))


def _asked_for(version: m.DocumentVersion, query: str) -> bool:
    """Whether the question names this version, as in "Catalog Revision 3"."""
    label = (version.version_label or "").removesuffix(" draft")
    return bool(label and re.search(rf"(?<!\w){re.escape(label)}(?!\w)", query, re.IGNORECASE))
