"""The eight REVWISE tools, independent of who calls them.

Every tool checks the caller's permission itself and only sees the caller's tenant. The tenant is never an
argument. Results share one envelope (guide 8.1); refusals are ToolProblem (guide 8.2).
"""

import hashlib
from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from packages import config
from packages.access import Caller
from packages.contracts.enums import (
    AnswerStatus,
    Applicability,
    DocumentType,
    DraftKind,
    InvestigationState,
    Priority,
    ReviewState,
)
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.domain.facts_loader import load_facts
from packages.integrations import slack
from packages.retrieval.embedding import Embedder
from packages.retrieval.search import search
from packages.rules import RULE_SET_VERSION
from packages.rules.applicability import ApplicabilityResult, evaluate_notice
from packages.rules.assessment import (
    Assessment,
    Conflict,
    assess_procedure,
    assess_revision,
    current_sources,
    find_conflicts,
)
from packages.rules.facts import Facts
from packages.rules.history import revision_history

TOOL_VERSION = "1.0.0"
MAX_QUOTE = 600
_SETTLED_BY_CONFIRMING = {"READ_FROM_SCAN", "READINGS_DIFFER"}
REPORT_SECTIONS = ("SUMMARY", "FINDINGS", "AFFECTED", "CONFLICTS", "EVIDENCE", "TRACE")
_STATUS_OF_NOTICE = {
    Applicability.APPLICABLE: AnswerStatus.CONFIRMED,
    Applicability.NOT_APPLICABLE: AnswerStatus.NOT_APPLICABLE,
    Applicability.UNKNOWN: AnswerStatus.INSUFFICIENT_EVIDENCE,
}


class ToolProblem(Exception):
    """A refusal the caller may see. The message never reveals another tenant's data."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ToolContext:
    engine: Engine
    embedder: Embedder | None
    caller: Caller
    as_of: date | None = None  # used when a tool call gives no date
    product_family: str | None = None
    investigation_id: str | None = None  # set while the REVWISE agent is working on one
    # The documents the user chose to look in, with their names. They limit the search, but never the rules: a
    # choice must not be able to hide a disagreement.
    documents: dict[str, str] = field(default_factory=dict)
    _facts: Facts | None = field(default=None, repr=False)

    @contextmanager
    def session(self, permission: str) -> Iterator[Session]:
        if not self.caller.may(permission):
            raise ToolProblem("FORBIDDEN", f"This needs the permission {permission}.")
        with tenant_session(self.engine, self.caller.tenant_id) as session:
            yield session

    def facts(self, session: Session) -> Facts:
        """One investigation sees one consistent set of facts, even if someone publishes meanwhile."""
        if self._facts is None or self.investigation_id is None:
            tenant = session.get_one(m.Tenant, self.caller.tenant_id)
            if "source_authority" not in tenant.config:
                raise ToolProblem("NOT_FOUND", "This tenant has no published documents yet.")
            self._facts = load_facts(session, self.caller.tenant_id)
        return self._facts

    def day(self, session: Session, stated: date | None) -> date:
        if stated or self.as_of:
            return stated or self.as_of
        tenant = session.get_one(m.Tenant, self.caller.tenant_id)
        return datetime.now(ZoneInfo(tenant.config.get("timezone", "UTC"))).date()


# --- shared pieces -------------------------------------------------------------------------------


def _envelope(
    ctx: ToolContext,
    session: Session,
    data: dict[str, Any],
    evidence_ids: Iterable[str],
    day: date | None = None,
    status: str | None = None,
    warnings: Iterable[str] = (),
) -> dict[str, Any]:
    evidence = cite(ctx, session, list(dict.fromkeys(evidence_ids)), day)
    trace = {"tool_version": TOOL_VERSION, "rule_set_version": RULE_SET_VERSION}
    if day:
        trace["as_of_date"] = day.isoformat()
    return {
        "ok": True,
        "result": {"status": status, "data": data},
        "evidence_refs": [e["id"] for e in evidence],
        "evidence": evidence,
        "warnings": [*warnings, *_open_findings(session, {e["document_id"] for e in evidence})],
        "trace": trace,
    }


def cite(ctx: ToolContext, session: Session, ids: list[str], day: date | None) -> list[dict[str, Any]]:
    """Where each claim or passage comes from, in the order asked for."""
    if not ids:
        return []
    standing = current_sources(ctx.facts(session), day) if day else {}
    found = {}
    for model in (m.EvidenceClaim, m.EvidenceChunk):
        rows = session.execute(
            select(model, m.DocumentPage, m.DocumentVersion, m.Document)
            .join(m.DocumentPage, m.DocumentPage.id == model.page_id)
            .join(m.DocumentVersion, m.DocumentVersion.id == m.DocumentPage.document_version_id)
            .join(m.Document, m.Document.id == m.DocumentVersion.document_id)
            .where(model.id.in_(ids))
        )
        for item, page, version, document in rows:
            place = {k: v for k, v in item.locator.items() if k in ("row", "sheet", "procedure", "step")}
            found[item.id] = {
                "id": item.id,
                "document_id": version.id,
                "document": f"{document.title}, {version.version_label}",
                "document_type": document.type,
                "page": page.number,
                **place,
                "quote": item.quote[:MAX_QUOTE],
            }
            if day:
                found[item.id]["standing"] = (
                    standing.get(version.id, "replaced by a newer version, or not issued yet") or "CURRENT"
                )
    return [found[i] for i in ids if i in found]


def published_names(session: Session, ids: Collection[str]) -> dict[str, str]:
    """The names of those document versions that are published in the session's tenant."""
    rows = session.execute(
        select(m.DocumentVersion.id, m.Document.title, m.DocumentVersion.version_label)
        .join(m.Document, m.Document.id == m.DocumentVersion.document_id)
        .join(m.ExtractionRun, m.ExtractionRun.document_version_id == m.DocumentVersion.id)
        .where(m.ExtractionRun.published, m.DocumentVersion.id.in_(ids))
        .order_by(m.Document.title, m.DocumentVersion.version_label)
    )
    return {id: f"{title}, {label}" for id, title, label in rows}


def _open_findings(session: Session, version_ids: set[str]) -> list[str]:
    """A document published in spite of open findings must not look fully checked in an answer."""
    rows = session.execute(
        select(m.Document.title, m.DocumentVersion.version_label, m.ExtractionRun.findings)
        .join(m.DocumentVersion, m.DocumentVersion.document_id == m.Document.id)
        .join(m.ExtractionRun, m.ExtractionRun.document_version_id == m.DocumentVersion.id)
        .where(m.ExtractionRun.published, m.DocumentVersion.id.in_(version_ids))
        .order_by(m.DocumentVersion.id)
    )
    warnings = []
    for title, label, findings in rows:
        open_ones = [f for f in findings if f["severity"] == "REVIEW"]
        if any(f["code"] in _SETTLED_BY_CONFIRMING for f in open_ones):
            corrected = any(f["code"] == "CORRECTED_BY_HAND" for f in findings)
            did = "corrected parts of it and confirmed its values" if corrected else "confirmed its values"
            warnings.append(f"{title}, {label} was read from a scan. A person {did}.")
        warnings += [
            f"{title}, {label} was published with an open finding: {f['message']}"
            for f in open_ones
            if f["code"] not in _SETTLED_BY_CONFIRMING
        ]
    return warnings


def conflict_id(conflict: Conflict) -> str:
    """The same disagreement between the same sources always gets the same id."""
    content = [
        conflict.part,
        conflict.attribute,
        *sorted(f"{s.value}|{s.evidence_ids}" for s in conflict.statements),
    ]
    return "cf_" + hashlib.sha256("\n".join(content).encode()).hexdigest()[:12]


def _conflict(conflict: Conflict) -> dict[str, Any]:
    return {
        "id": conflict_id(conflict),
        "part_number": conflict.part,
        "about": conflict.attribute.value,
        "statements": [
            {
                "says": s.value,
                "document": f"{s.source.title}, {s.source.label}",
                "authority": s.source.authority_class,
                "evidence_ids": list(s.evidence_ids),
            }
            for s in conflict.statements
        ],
    }


def _notice(result: ApplicabilityResult) -> dict[str, Any]:
    return {
        "change_ref": result.change_ref,
        "applicability": result.result.value,
        "checks": [asdict(c) for c in result.checks],
    }


def _family(
    ctx: ToolContext, facts: Facts, stated: str | None, serial: str | None, part: str | None
) -> str | None:
    """The stated family, else the one that fits the serial or the part, else the only one there is."""
    if stated or ctx.product_family:
        return stated or ctx.product_family
    fitting = [f.code for f in facts.families.values() if serial and f.parse(serial) is not None]
    fitting = fitting or [family for family, number in facts.parts if number == part]
    fitting = fitting or list(facts.families)
    return fitting[0] if len(fitting) == 1 else None


def _known_part(facts: Facts, family: str | None, part: str) -> tuple[str, str]:
    matches = [key for key in facts.parts if key[1] == part and family in (None, key[0])]
    if not matches:
        raise ToolProblem("NOT_FOUND", f"Part {part} is not in the published documents.")
    if len(matches) > 1:
        raise ToolProblem("AMBIGUOUS_MATCH", f"Part {part} exists in several product families. Name one.")
    return matches[0]


# --- reading --------------------------------------------------------------------------------------------


def search_engineering_evidence(
    ctx: ToolContext,
    query: str,
    document_types: list[DocumentType] | None = None,
    part_number: str | None = None,
    as_of_date: date | None = None,
    top_k: int = 5,
) -> dict[str, Any]:
    with ctx.session("investigation:read") as session:
        day = ctx.day(session, as_of_date)
        ctx.facts(session)
        found = search(
            session, ctx.caller.tenant_id, query, day, ctx.embedder,
            document_types=document_types or (), part_number=part_number,
            documents=ctx.documents, top_k=top_k,
        )  # fmt: skip
        # A passage may hold several claims about the same words. Cite one of them, or else the passage.
        cited = [h.evidence_ids[0] if h.evidence_ids else h.passage_id for h in found.hits]
        where = " in the documents the user chose" if ctx.documents else ""
        data = {"passages": cited, "note": None if cited else f"Nothing was found{where}."}
        return _envelope(ctx, session, data, cited, day, warnings=found.warnings)


def get_part_revision_history(
    ctx: ToolContext, part_number: str, product_family: str | None = None
) -> dict[str, Any]:
    with ctx.session("parts:read") as session:
        facts = ctx.facts(session)
        part = facts.parts[_known_part(facts, product_family or ctx.product_family, part_number)]
        history = revision_history(part)
        notices = [
            {"change_ref": n.change_ref, "status": n.status, "previous": i.previous, "new": i.new,
             "effective_date": n.effective_date and n.effective_date.isoformat(),
             "serials": i.serials and asdict(i.serials)}
            for n in facts.notices.values()
            for i in n.items
            if (n.family, i.part) == (part.family, part.number)
        ]  # fmt: skip
        data = {
            "part_number": part.number,
            "product_family": part.family,
            "order_oldest_first": [list(chain) for chain in history.chains],
            "problems": list(history.problems),
            "revisions": [
                {"revision": r.code, "lifecycle_status": r.lifecycle.value,
                 "valid_from": r.valid_from and r.valid_from.isoformat(),
                 "valid_to": r.valid_to and r.valid_to.isoformat(), "evidence_id": r.evidence_id}
                for r in part.revisions
            ],
            "replacements": [asdict(s) for s in part.supersessions],
            "change_notices": notices,
        }  # fmt: skip
        return _envelope(ctx, session, data, history.evidence_ids)


def check_serial_applicability(
    ctx: ToolContext,
    machine_serial: str | None = None,
    part_number: str | None = None,
    revision: str | None = None,
    change_ref: str | None = None,
    procedure_ref: str | None = None,
    product_family: str | None = None,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    if sum(x is not None for x in (part_number, change_ref, procedure_ref)) != 1:
        raise ToolProblem("INVALID_ARGUMENT", "Give exactly one of part_number, change_ref or procedure_ref.")
    if revision is not None and part_number is None:
        raise ToolProblem("INVALID_ARGUMENT", "A revision needs a part_number.")
    with ctx.session("applicability:read") as session:
        facts, day = ctx.facts(session), ctx.day(session, as_of_date)
        family = _family(ctx, facts, product_family, machine_serial, part_number)
        if change_ref:
            result = evaluate_notice(facts, change_ref, family, machine_serial, day)
            data = _notice(result) | {"missing": list(result.missing)}
            return _envelope(ctx, session, data, result.evidence_ids, day, _STATUS_OF_NOTICE[result.result])
        if procedure_ref:
            answer = assess_procedure(facts, family, procedure_ref, machine_serial, day)
        else:
            answer = assess_revision(facts, family, part_number, machine_serial, day, revision)
        return _envelope(ctx, session, _assessment(answer), answer.evidence_ids, day, answer.status)


def _assessment(answer: Assessment) -> dict[str, Any]:
    return {
        "summary": answer.summary,
        "revision_to_fit": answer.revision,
        "statements": [
            {
                "says": s.value,
                "document": f"{s.source.title}, {s.source.label}",
                "evidence_ids": list(s.evidence_ids),
            }
            for s in answer.statements
        ],
        "conflicts": [_conflict(c) for c in answer.conflicts],
        "change_notices": [_notice(n) for n in answer.notices],
        "not_counted": [
            {"why": a.reason, "says": a.statement.value, "evidence_ids": list(a.statement.evidence_ids)}
            for a in answer.set_aside
        ],
        "missing": list(answer.missing),
    }


def affected_procedures(
    session: Session, facts: Facts, number: str, revision: str | None, day: date
) -> tuple[list[dict[str, Any]], list[str]]:
    """The current procedures that use a part, with their steps, and the evidence for them."""
    standing = current_sources(facts, day)
    rows = session.execute(
        select(m.Procedure, m.ProcedureStep, m.ProcedurePartLink, m.PartRevision.revision_code)
        .join(m.ProcedureStep, m.ProcedureStep.procedure_id == m.Procedure.id)
        .join(m.ProcedurePartLink, m.ProcedurePartLink.procedure_step_id == m.ProcedureStep.id)
        .join(m.Part, m.Part.id == m.ProcedurePartLink.part_id)
        .outerjoin(m.PartRevision, m.PartRevision.id == m.ProcedurePartLink.part_revision_id)
        .where(m.Part.part_number == number)
        .order_by(m.Procedure.id, m.ProcedureStep.step_no)
    )
    procedures: dict[str, dict[str, Any]] = {}
    evidence = []
    for procedure, step, link, code in rows:
        if standing.get(procedure.document_version_id, "no") is not None:
            continue
        if revision and code not in (None, revision):
            continue
        entry = procedures.setdefault(
            procedure.procedure_ref,
            {"procedure": procedure.procedure_ref, "title": procedure.title, "steps": []},
        )
        entry["steps"].append(
            {
                "step": step.step_no,
                "use": link.relation_type,
                "revision": code,
                "evidence_id": step.evidence_id,
            }
        )
        evidence.append(step.evidence_id)
    for p in facts.procedures:  # a procedure that sends the technician to an affected one is affected too
        calls = sorted(set(p.calls) & procedures.keys())
        if standing.get(p.source.version_id, "no") is None and calls:
            entry = procedures.setdefault(p.ref, {"procedure": p.ref, "title": None, "steps": []})
            entry["calls"] = calls
    return list(procedures.values()), evidence


def find_affected_procedures(
    ctx: ToolContext,
    part_number: str,
    revision: str | None = None,
    product_family: str | None = None,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    with ctx.session("procedures:read") as session:
        facts, day = ctx.facts(session), ctx.day(session, as_of_date)
        family, number = _known_part(facts, product_family or ctx.product_family, part_number)
        if revision and facts.parts[family, number].revision(revision) is None:
            raise ToolProblem("NOT_FOUND", f"{number} revision {revision} is not on record.")
        procedures, evidence = affected_procedures(session, facts, number, revision, day)
        data = {"part_number": number, "revision": revision, "procedures": procedures}
        return _envelope(ctx, session, data, evidence, day)


def detect_document_conflicts(
    ctx: ToolContext,
    part_number: str,
    machine_serial: str | None = None,
    product_family: str | None = None,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    with ctx.session("conflicts:read") as session:
        facts, day = ctx.facts(session), ctx.day(session, as_of_date)
        family, number = _known_part(facts, product_family or ctx.product_family, part_number)
        if machine_serial and facts.families[family].parse(machine_serial) is None:
            raise ToolProblem("INVALID_ARGUMENT", f"{machine_serial!r} is not a valid {family} serial.")
        conflicts = find_conflicts(facts, family, number, machine_serial, day)
        data = {"part_number": number, "conflicts": [_conflict(c) for c in conflicts]}
        status = AnswerStatus.REVIEW_REQUIRED if conflicts else None
        return _envelope(ctx, session, data, (e for c in conflicts for e in c.evidence_ids), day, status)


# --- internal records: pending reviews and drafts, never anything that leaves the system ---------


def _investigation(ctx: ToolContext, session: Session, stated: str | None) -> m.Investigation:
    if ctx.investigation_id and stated not in (None, ctx.investigation_id):
        raise ToolProblem("FORBIDDEN", "Only the current investigation can be used here.")
    wanted = stated or ctx.investigation_id
    found = wanted and session.scalar(select(m.Investigation).where(m.Investigation.id == wanted))
    if not found:
        raise ToolProblem("NOT_FOUND", "The investigation was not found.")
    return found


def _audit(ctx: ToolContext, session: Session, action: str, subject_id: str, detail: dict[str, Any]) -> None:
    session.add(
        m.AuditEvent(
            tenant_id=ctx.caller.tenant_id,
            id=f"ae_{uuid4().hex}",
            actor_id=ctx.caller.user_id,
            action=action,
            subject_id=subject_id,
            detail=detail,
        )
    )
    session.flush()


def create_engineering_review(
    ctx: ToolContext,
    summary: str,
    conflict_ids: list[str] | None = None,
    priority: Priority = Priority.NORMAL,
    investigation_id: str | None = None,
) -> dict[str, Any]:
    """Safe to repeat: an investigation has at most one review case."""
    with ctx.session("reviews:create") as session:
        investigation = _investigation(ctx, session, investigation_id)
        existing = select(m.ReviewCase).where(m.ReviewCase.investigation_id == investigation.id)
        case, created = session.scalar(existing), False
        if case is None:
            if unknown := set(conflict_ids or ()) - _conflicts_seen(session, investigation):
                raise ToolProblem("INVALID_ARGUMENT", f"Unknown conflict ids: {', '.join(sorted(unknown))}.")
            case = m.ReviewCase(
                tenant_id=ctx.caller.tenant_id,
                id=f"rc_{uuid4().hex}",
                investigation_id=investigation.id,
                state=ReviewState.PENDING,
                priority=priority,
                summary=summary,
                conflict_ids=sorted(set(conflict_ids or ())),
                created_by=ctx.caller.user_id,
            )
            try:
                with session.begin_nested():
                    session.add(case)
                created = True
            except IntegrityError:  # created by someone else at the same moment
                case = session.scalars(existing).one()
            else:
                detail = {"investigation_id": investigation.id, "conflict_ids": case.conflict_ids}
                _audit(ctx, session, "review.created", case.id, detail)
        data = {"review_case_id": case.id, "state": case.state, "created": created}
        return _envelope(ctx, session, data, ())


def _conflicts_seen(session: Session, investigation: m.Investigation) -> set[str]:
    outputs = session.scalars(
        select(m.ToolEvent.output).where(m.ToolEvent.investigation_id == investigation.id)
    )
    seen = {c["id"] for o in outputs for c in (o.get("result") or {}).get("data", {}).get("conflicts", ())}
    return seen | {c["id"] for c in (investigation.answer or {}).get("conflicts", ())}


def generate_impact_report(
    ctx: ToolContext, investigation_id: str | None = None, include_sections: list[str] | None = None
) -> dict[str, Any]:
    with ctx.session("reports:create") as session:
        i = _investigation(ctx, session, investigation_id)
        if i.state != InvestigationState.COMPLETED:
            raise ToolProblem("INVALID_ARGUMENT", "The investigation is not finished.")
        sections, answer = include_sections or list(REPORT_SECTIONS), i.answer
        if unknown := set(sections) - set(REPORT_SECTIONS):
            raise ToolProblem("INVALID_ARGUMENT", f"Unknown sections: {', '.join(sorted(unknown))}.")
        chosen = i.context.get("document_ids", ())
        body: dict[str, Any] = {
            "title": f"Impact report for investigation {i.id}",
            "notice": "Draft for internal use. Not an engineering release or a repair instruction.",
            "investigation_id": i.id,
            "workspace": session.get_one(m.Tenant, i.tenant_id).name,
            "requested_by": i.actor_id,
            "requested_at": i.created_at.isoformat(),
            "question": i.question,
            "context": {k: v for k, v in i.context.items() if k != "document_ids"}
            | ({"searched only in": "; ".join(published_names(session, chosen).values())} if chosen else {}),
            "as_of_date": i.as_of.isoformat(),
            "status": answer["status"],
            "required_approver": "ADMIN" if answer["status"] == AnswerStatus.REVIEW_REQUIRED else None,
        }
        if "SUMMARY" in sections:
            names = ("summary", "assumptions", "warnings", "missing_information", "recommended_next_action")
            body["summary"] = {name: answer[name] for name in names}
        if "FINDINGS" in sections:
            body["findings"] = answer["findings"]
        events = session.scalars(
            select(m.ToolEvent).where(m.ToolEvent.investigation_id == i.id).order_by(m.ToolEvent.position)
        ).all()
        if "AFFECTED" in sections:
            body["affected"] = _affected(ctx, session, i, events)
        if "CONFLICTS" in sections:
            body["conflicts"] = answer["conflicts"]
        if "EVIDENCE" in sections:
            body["evidence"] = answer["evidence"]
        if "TRACE" in sections:
            review = session.scalar(select(m.ReviewCase.id).where(m.ReviewCase.investigation_id == i.id))
            # Not the drafts, or a report would refer to itself and never be the same twice.
            audited = session.execute(
                select(m.AuditEvent.id, m.AuditEvent.action, m.AuditEvent.created_at)
                .where(m.AuditEvent.subject_id.in_([x for x in (i.id, review) if x]))
                .order_by(m.AuditEvent.created_at, m.AuditEvent.id)
            )
            body["trace"] = {
                "provider": i.provider,
                "model": i.model_id,
                "prompt_version": i.prompt_version,
                "rule_set_version": RULE_SET_VERSION,
                "authority_policy_version": ctx.facts(session).policy.version,
                "review_case_id": review,
                "audit_events": [
                    {"id": id, "action": action, "at": at.isoformat()} for id, action, at in audited
                ],
                "rule_results": [_rule_result(e) for e in events if e.tool in _RULE_TOOLS and not e.is_error],
                "tool_calls": [
                    {"id": e.id, "tool": e.tool, "input": e.input, "error": e.is_error} for e in events
                ],
            }
        return _save_draft(ctx, session, DraftKind.IMPACT_REPORT, i.id, None, body)


_RULE_TOOLS = ("check_serial_applicability",)


def _rule_result(event: m.ToolEvent) -> dict[str, Any]:
    """One decision of the rules in short form: what was asked, the outcome and each condition."""
    result = event.output["result"]
    data = result["data"]
    notices = data.get("change_notices", [data] if "change_ref" in data else [])
    return {
        "id": event.id,
        "asked": {k: v for k, v in event.input.items() if v},
        "status": result["status"],
        "summary": data.get("summary"),
        "change_notices": notices,
        "missing": data.get("missing", []),
    }


def _affected(
    ctx: ToolContext, session: Session, i: m.Investigation, events: Iterable[m.ToolEvent]
) -> list[dict[str, Any]]:
    """Every part the investigation looked at or found a conflict about, and where it is used."""
    from packages.tools.impact import affected  # it builds on this module

    named = [e.input.get("part_number") for e in events if not e.is_error]
    named += [c["part_number"] for c in i.answer["conflicts"]]
    facts, found = ctx.facts(session), []
    for number in dict.fromkeys(n for n in named if n):
        for family, _ in [key for key in facts.parts if key[1] == number]:
            parts = affected(ctx, session, facts, family, number, i.as_of)
            history = [
                {"revision": r.code, "status": r.lifecycle.value}
                for r in facts.parts[family, number].revisions
            ]
            found.append({"part_number": number, "revisions": history} | parts)
    return found


def draft_dealer_notification(
    ctx: ToolContext, review_case_id: str, audience_context: str | None = None
) -> dict[str, Any]:
    """Only for an approved review. There is no way to send it from here."""
    with ctx.session("comms:draft") as session:
        case, i = _approved(ctx, session, review_case_id)
        body = {
            "notice": "DRAFT - NOT SENT. Check and send it through your own channels.",
            "audience": audience_context,
            "subject": f"Engineering review decision {case.id}",
            "question": i.question,
            "decision": case.reason,
            "decided_at": case.decided_at.isoformat(),
            "documents": sorted({e["document"] for e in (i.answer or {}).get("evidence", ())}),
        }
        return _save_draft(ctx, session, DraftKind.DEALER_NOTIFICATION, i.id, case.id, body)


def draft_slack_message(ctx: ToolContext, review_case_id: str) -> dict[str, Any]:
    """Word a Slack message about an approved decision and what the change touches. This does not send it."""
    with ctx.session("comms:draft") as session:
        case, i = _approved(ctx, session, review_case_id)
        events = session.scalars(
            select(m.ToolEvent).where(m.ToolEvent.investigation_id == i.id).order_by(m.ToolEvent.position)
        ).all()
        address = config.app_url()
        body = {
            "notice": "NOT SENT YET. Check the text before you send it.",
            "message": slack.message(
                question=i.question,
                decision=case.reason,
                decided_at=case.decided_at,
                conflicts=(i.answer or {}).get("conflicts", ()),
                affected=_affected(ctx, session, i, events) if i.answer else (),
                link=f"{address}/reviews#{case.id}" if address else None,
            ),
        }
        return _save_draft(ctx, session, DraftKind.SLACK_MESSAGE, i.id, case.id, body)


def _approved(ctx: ToolContext, session: Session, id: str) -> tuple[m.ReviewCase, m.Investigation]:
    case = session.scalar(select(m.ReviewCase).where(m.ReviewCase.id == id))
    if case is None or ctx.investigation_id not in (None, case.investigation_id):
        raise ToolProblem("NOT_FOUND", "The review case was not found.")
    if case.state != ReviewState.APPROVED:
        raise ToolProblem("FORBIDDEN", "The review case has not been approved.")
    i = session.scalars(select(m.Investigation).where(m.Investigation.id == case.investigation_id)).one()
    return case, i


def _save_draft(
    ctx: ToolContext,
    session: Session,
    kind: DraftKind,
    investigation_id: str,
    case_id: str | None,
    body: dict,
) -> dict[str, Any]:
    """Safe to repeat: an identical draft is returned instead of being stored twice."""
    same = select(m.Draft).where(
        m.Draft.investigation_id == investigation_id, m.Draft.kind == kind, m.Draft.body == body
    )
    draft = session.scalar(same.limit(1))
    if draft is None:
        draft = m.Draft(
            tenant_id=ctx.caller.tenant_id,
            id=f"dr_{uuid4().hex}",
            investigation_id=investigation_id,
            review_case_id=case_id,
            kind=kind,
            body=body,
            created_by=ctx.caller.user_id,
        )
        session.add(draft)
        session.flush()
        _audit(ctx, session, f"draft.{kind.lower()}", draft.id, {"investigation_id": investigation_id})
    return _envelope(ctx, session, {"draft_id": draft.id, "kind": kind.value, "draft": body}, ())
