"""What a change notice, or the parts of an investigation, touch elsewhere. Read-only and without a model."""

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.contracts.enums import Applicability, DocumentType
from packages.domain import models as m
from packages.rules.applicability import evaluate_notice
from packages.rules.assessment import current_sources, find_conflicts
from packages.rules.facts import Facts, Notice
from packages.tools.service import (
    ToolContext,
    ToolProblem,
    _conflict,
    affected_procedures,
    cite,
)


def change_impact(ctx: ToolContext, document_id: str) -> dict[str, Any]:
    """For a change notice: the machines it covers, and where the changed parts are used."""
    with ctx.session("procedures:read") as session:
        if "source_authority" not in session.get_one(m.Tenant, ctx.caller.tenant_id).config:
            raise ToolProblem("NOT_FOUND", "Nothing has been published yet.")
        facts = ctx.facts(session)
        notice = next((n for n in facts.notices.values() if n.source.version_id == document_id), None)
        if notice is None:
            raise ToolProblem("NOT_FOUND", "This is not a published change notice.")
        # A notice that takes effect later is shown as it will be on that day.
        day = max(ctx.day(session, None), notice.effective_date or date.min)
        return {
            "change_ref": notice.change_ref,
            "status": notice.status,
            "effective_date": notice.effective_date and notice.effective_date.isoformat(),
            "as_of_date": day.isoformat(),
            "machines": covered(session, facts, notice, day),
            "changes": where_used(ctx, session, facts, notice, day),
        }


def where_used(
    ctx: ToolContext, session: Session, facts: Facts, notice: Notice, day: date
) -> list[dict[str, Any]]:
    """Each change of a notice, with the procedures and lists that name the part."""
    return [
        {
            "part_number": i.part,
            "from_revision": i.previous,
            "to_revision": i.new,
            "serial_from": i.serials and i.serials.first,
            "serial_to": i.serials and i.serials.last,
            "excluded": [list(pair) for pair in i.serials.exclusions] if i.serials else [],
        }
        | affected(ctx, session, facts, notice.family, i.part, day)
        for i in notice.items
    ]


def affected(
    ctx: ToolContext, session: Session, facts: Facts, family: str, part: str, day: date
) -> dict[str, Any]:
    """Current procedures and lists that name a part, and what the documents disagree about."""
    standing = current_sources(facts, day)
    types = dict(session.execute(select(m.Document.id, m.Document.type)).all())
    lists = (DocumentType.PARTS_CATALOG, DocumentType.BOM_EXPORT)
    listed = [
        x
        for x in facts.listings
        if (x.family, x.part) == (family, part)
        and standing.get(x.source.version_id, "not current") is None
        and types.get(x.source.document_id) in lists
    ]
    places = {e["id"]: e for e in cite(ctx, session, [i for x in listed for i in x.evidence_ids], day)}
    procedures, _ = affected_procedures(session, facts, part, None, day)
    return {
        "procedures": procedures,
        "listed_in": [
            {
                "document": places[x.evidence_ids[0]]["document"],
                "revision": x.revision,
                "quantity": x.quantity,
                "serial_from": x.serials and x.serials.first,
                "serial_to": x.serials and x.serials.last,
                "evidence_id": x.evidence_ids[0],
            }
            for x in listed
            if x.evidence_ids[0] in places
        ],
        "conflicts": [_conflict(c) for c in find_conflicts(facts, family, part, None, day)],
    }


def covered(session: Session, facts: Facts, notice: Notice, day: date) -> list[str]:
    """The registered machines the rules say the notice applies to."""
    serials = session.scalars(
        select(m.Machine.serial)
        .join(m.ProductFamily, m.ProductFamily.id == m.Machine.product_family_id)
        .where(m.ProductFamily.code == notice.family)
        .order_by(m.Machine.serial)
    )
    return [
        s
        for s in serials
        if evaluate_notice(facts, notice.change_ref, notice.family, s, day).result is Applicability.APPLICABLE
    ]
