"""What the current documents disagree about, and who takes care of it."""

from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Request
from sqlalchemy import select

from apps.api.documents import Access, _access
from apps.api.errors import ApiError
from apps.api.investigations import people
from packages.contracts import discrepancies as c
from packages.domain import models as m
from packages.domain.discrepancies import check_documents
from packages.tools.service import ToolContext, cite

router = APIRouter(prefix="/api/v1/discrepancies", tags=["discrepancies"])
Read = Annotated[Access, _access("conflicts:read")]
Work = Annotated[Access, _access("discrepancies:plan")]
NEWEST_CLOSED = 100
_PLACE = ("page", "row", "procedure", "step", "quote")
_OWN = (
    "id",
    "product_family",
    "part_number",
    "attribute",
    "first_seen_at",
    "changed_at",
    "resolved_at",
    "owner_id",
    "due_on",
    "note",
)


@router.get("")
def list_discrepancies(request: Request, access: Read, resolved: bool = False) -> list[c.Discrepancy]:
    """Open ones, or the latest that were settled."""
    d = m.Discrepancy
    query = select(d).where(d.resolved_at.is_not(None) if resolved else d.resolved_at.is_(None))
    order = d.resolved_at.desc() if resolved else d.first_seen_at
    rows = access.session.scalars(
        query.order_by(order, d.part_number, d.attribute).limit(NEWEST_CLOSED if resolved else None)
    )
    return _shown(request, access, rows.all())


@router.post("/check")
def check_now(access: Work) -> c.CheckResult:
    """Compare all documents now, instead of waiting for the daily check."""
    return c.CheckResult(**vars(check_documents(access.session, access.caller.tenant_id)))


@router.post("/{discrepancy_id}")
def plan(request: Request, access: Work, discrepancy_id: str, body: c.Plan) -> c.Discrepancy:
    """Say who takes care of it, until when, and what is planned. Only the documents can settle it."""
    session, caller = access.session, access.caller
    entry = session.scalar(select(m.Discrepancy).where(m.Discrepancy.id == discrepancy_id).with_for_update())
    if entry is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    if entry.resolved_at:
        raise ApiError(409, "ALREADY_SETTLED", "The documents agree about this by now.")
    wanted = {name: getattr(body, name) for name in body.model_fields_set & {"due_on", "note"}}
    if body.mine is not None:
        wanted["owner_id"] = caller.user_id if body.mine else None
    if "note" in wanted:
        wanted["note"] = wanted["note"] or None
    changed = {name: value for name, value in wanted.items() if getattr(entry, name) != value}
    if changed:
        for name, value in changed.items():
            setattr(entry, name, value)
        detail = {name: str(value) if value else None for name, value in changed.items()}
        session.add(m.audit(caller.tenant_id, caller.user_id, "discrepancy.planned", entry.id, detail))
        session.flush()
    return _shown(request, access, [entry])[0]


def _shown(request: Request, access: Access, rows: Sequence[m.Discrepancy]) -> list[c.Discrepancy]:
    ids = [i for d in rows for s in d.details["statements"] for i in s["evidence_ids"]]
    context = ToolContext(request.app.state.engine, None, access.caller)
    places = {e["id"]: e for e in cite(context, access.session, list(dict.fromkeys(ids)), None)}
    names = people(request, {d.owner_id for d in rows if d.owner_id})
    result = []
    for d in rows:
        sides = []
        for s in d.details["statements"]:
            found = [places[i] for i in s["evidence_ids"] if i in places]
            sides.append(
                c.Side(
                    says=s["says"],
                    document_id=s["document_id"],
                    document=found[0]["document"] if found else "",
                    differs=s["differs"],
                    places=[
                        c.Place(evidence_id=e["id"], **{k: e[k] for k in _PLACE if k in e}) for e in found
                    ],
                )
            )
        result.append(
            c.Discrepancy(
                **{name: getattr(d, name) for name in _OWN},
                sides=sides,
                machines=d.details["machines"],
                machine_count=d.details["machine_count"],
                owner=names.get(d.owner_id or ""),
            )
        )
    return result
