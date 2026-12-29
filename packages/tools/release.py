"""Before a change notice comes into force: which documents would no longer be right?"""

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.contracts.enums import DocumentType, RunState
from packages.domain import models as m
from packages.domain.discrepancies import SHOWN_MACHINES, contradicts
from packages.domain.dry_run import DryRun, release
from packages.rules.assessment import Statement, find_conflicts
from packages.tools.impact import covered, where_used
from packages.tools.service import ToolContext, ToolProblem, cite

_NOT_PLANNED = {"REJECTED", "CANCELLED", "WITHDRAWN"}


def release_check(ctx: ToolContext, document_id: str) -> dict[str, Any]:
    with ctx.session("conflicts:read") as session:
        version, run = _notice(session, document_id)
        tenant = session.get_one(m.Tenant, ctx.caller.tenant_id)
        if "source_authority" not in tenant.config:
            raise ToolProblem("NOT_FOUND", "Nothing has been published yet.")
        stated = session.scalar(
            select(m.EvidenceClaim.object["status"].astext)
            .join(m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id)
            .where(m.DocumentPage.run_id == run.id, m.EvidenceClaim.predicate == "HAS_STATUS")
        )
        if stated in _NOT_PLANNED:
            message = f"This notice is {stated.lower()}, so it will not be released."
            raise ToolProblem("INVALID_ARGUMENT", message)
        today = ctx.day(session, None)
        tried = release(session, version, run, today)
        result = {
            "document_id": document_id,
            "status": stated,
            "effective_date": version.effective_at and version.effective_at.isoformat(),
            "problems": list(tried.problems),
            "to_update": [],
            "settled": [],
            "change_ref": None,
            "checked_for": None,
            "machines": [],
            "changes": [],
        }
        if tried.after and not tried.notice:
            result["problems"] = ["The number or the status of the notice could not be read."]
        if not tried.after or not tried.notice:
            return result | {"ready": False}
        notice, day = tried.notice, max(today, tried.notice.effective_date or today)
        to_update = _to_update(ctx, session, tried, day)
        return result | {
            "ready": not to_update,
            "to_update": to_update,
            "settled": _settled(tried, day),
            "change_ref": notice.change_ref,
            "checked_for": day.isoformat(),
            "machines": covered(session, tried.after, notice, day),
            "changes": where_used(ctx, session, tried.after, notice, day),
        }


def _notice(session: Session, document_id: str) -> tuple[m.DocumentVersion, m.ExtractionRun]:
    version = session.scalar(select(m.DocumentVersion).where(m.DocumentVersion.id == document_id))
    document = version and version.document_id and session.scalar(
        select(m.Document).where(m.Document.id == version.document_id)
    )  # fmt: skip
    if not document or document.type != DocumentType.ENGINEERING_CHANGE_NOTICE:
        raise ToolProblem("NOT_FOUND", "This is not a change notice.")
    run = session.scalars(
        select(m.ExtractionRun)
        .where(m.ExtractionRun.document_version_id == version.id)
        .order_by(m.ExtractionRun.created_at.desc(), m.ExtractionRun.id)
        .limit(1)
    ).one()
    if run.state not in (RunState.READY, RunState.REVIEW_REQUIRED):
        raise ToolProblem("INVALID_ARGUMENT", "The notice has not been read successfully.")
    return version, run


def _to_update(ctx: ToolContext, session: Session, tried: DryRun, day: Any) -> list[dict[str, Any]]:
    """Every statement that contradicts the notice, by document. Here the notice itself is the measure, not
    the rank of the sources: the question is what has to follow if it is released."""
    facts, notice = tried.after, tried.notice
    machines = session.scalars(
        select(m.Machine.serial)
        .join(m.ProductFamily, m.ProductFamily.id == m.Machine.product_family_id)
        .where(m.ProductFamily.code == notice.family)
        .order_by(m.Machine.serial)
    ).all()
    wrong: dict[tuple[str, Statement], tuple[set[str], list[str]]] = {}
    for part in dict.fromkeys(i.part for i in notice.items):
        for serial in (None, *machines):  # without a serial, also ranges in which no machine is registered
            for conflict in find_conflicts(facts, notice.family, part, serial, day):
                own = [s for s in conflict.statements if s.source.version_id == notice.source.version_id]
                for s in conflict.statements if own else ():
                    if s in own or not contradicts(s, own, conflict.attribute):
                        continue
                    expected, concerned = wrong.setdefault((part, s), (set(), []))
                    expected |= {f"allow revision {s.forbids}"} if s.forbids else {
                        f"revision {o.fits}" for o in own if o.fits
                    }  # fmt: skip
                    if serial:
                        concerned.append(serial)
    places = {e["id"]: e for e in cite(ctx, session, [i for _, s in wrong for i in s.evidence_ids], None)}
    documents: dict[str, dict[str, Any]] = {}
    for (part, s), (expected, concerned) in wrong.items():
        source = s.source
        entry = documents.setdefault(
            source.version_id,
            {"document_id": source.version_id, "document": f"{source.title}, {source.label}", "items": []},
        )
        entry["items"].append(
            {
                "part_number": part,
                "says": s.value,
                "expected": sorted(expected),
                "machines": concerned[:SHOWN_MACHINES],
                "machine_count": len(concerned),
                "evidence": [places[i] for i in s.evidence_ids if i in places],
            }
        )
    return sorted(documents.values(), key=lambda d: d["document"])


def _settled(tried: DryRun, day: Any) -> list[dict[str, str]]:
    """Today's disagreements about the changed parts that the notice would end."""
    found = defaultdict(set)
    for name, facts in (("before", tried.before), ("after", tried.after)):
        for item in tried.notice.items:
            for c in find_conflicts(facts, tried.notice.family, item.part, None, day):
                found[name].add((item.part, c.attribute.value))
    return [{"part_number": p, "about": a} for p, a in sorted(found["before"] - found["after"])]
