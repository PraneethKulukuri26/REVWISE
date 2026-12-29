"""Search the published documents."""

from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request

from apps.api.documents import Read
from packages.contracts import documents as c
from packages.contracts.enums import DocumentType
from packages.domain import models as m
from packages.retrieval.search import MAX_QUERY, MAX_RESULTS, search

router = APIRouter(prefix="/api/v1", tags=["search"])


@router.get("/search")
def search_documents(
    request: Request,
    access: Read,
    q: Annotated[str, Query(min_length=2, max_length=MAX_QUERY)],
    as_of: date | None = None,
    type: Annotated[list[DocumentType] | None, Query()] = None,
    part_number: Annotated[str | None, Query(max_length=50)] = None,
    top_k: Annotated[int, Query(ge=1, le=MAX_RESULTS)] = 5,
) -> c.SearchResponse:
    """Find passages by part number, by words or by meaning. The date decides which versions are current."""
    tenant_id = access.caller.tenant_id
    if as_of is None:
        tenant = access.session.get_one(m.Tenant, tenant_id)
        as_of = datetime.now(ZoneInfo(tenant.config.get("timezone", "UTC"))).date()
    result = search(
        access.session,
        tenant_id,
        q,
        as_of,
        request.app.state.embedder,
        document_types=type or (),
        part_number=part_number,
        top_k=top_k,
    )
    return c.SearchResponse(
        as_of=as_of,
        passages=[c.Passage.model_validate(hit) for hit in result.hits],
        warnings=list(result.warnings),
    )
