"""Convert stored records into the plain inputs used by packages.rules."""

import re
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.contracts.enums import LifecycleStatus, PartRelation, VersionStatus
from packages.domain import models as m
from packages.rules import facts as f

_NOT_FACTS = {
    m.EvidenceChunk,
    m.AuditEvent,
    m.Membership,
    m.Investigation,
    m.ToolEvent,
    m.ReviewCase,
    m.Draft,
    m.Discrepancy,
    m.BenchmarkRun,
    m.BenchmarkResult,
}
_CALLED_PROCEDURE = re.compile(r"\bprocedure (SP-\d+)", re.IGNORECASE)


def load_sources(session: Session, tenant_id: str) -> f.Facts:
    """Only the published documents and the authority policy, for questions about which version counts."""
    records: list[m.Base] = [session.get_one(m.Tenant, tenant_id)]
    for model in (m.Document, m.DocumentVersion, m.ExtractionRun):
        records += session.scalars(select(model).where(model.tenant_id == tenant_id))
    return facts_from_records(records)


def load_facts(session: Session, tenant_id: str) -> f.Facts:
    """Read one tenant's records. Every query is limited to that tenant."""
    records: list[m.Base] = [session.get_one(m.Tenant, tenant_id)]
    for mapper in m.Base.registry.mappers:
        if issubclass(mapper.class_, m.TenantOwned) and mapper.class_ not in _NOT_FACTS:
            records += session.scalars(select(mapper.class_).where(mapper.class_.tenant_id == tenant_id))
    return facts_from_records(records)


def facts_from_records(records: Iterable[m.Base]) -> f.Facts:
    """Build the rule inputs from one tenant's records, in a stable order.

    Only published runs count. An uploaded file must not change an answer until its facts have been
    turned into records, and a new manual must not silently push out the version the rules know.
    """
    tables: dict[type, dict[str, Any]] = {}
    for record in sorted(records, key=lambda r: r.id):
        tables.setdefault(type(record), {})[record.id] = record

    def rows(model: type) -> dict[str, Any]:
        return tables.get(model, {})

    (tenant,) = rows(m.Tenant).values()
    authority = tenant.config["source_authority"]
    policy = f.AuthorityPolicy(
        authority["policy_version"], authority["ranks"], frozenset(authority["never_authoritative"])
    )
    family_code = {x.id: x.code for x in rows(m.ProductFamily).values()}
    published = {r.id: r.document_version_id for r in rows(m.ExtractionRun).values() if r.published}
    sources = {
        v.id: f.Source(
            v.id,
            v.document_id,
            rows(m.Document)[v.document_id].title,
            v.version_label,
            v.authority_class,
            VersionStatus(v.status),
            v.issued_at,
        )
        for v in rows(m.DocumentVersion).values()
        if v.id in published.values()
    }
    pages = {k: p for k, p in rows(m.DocumentPage).items() if p.run_id in published}
    claims = {k: c for k, c in rows(m.EvidenceClaim).items() if c.page_id in pages}

    def version_of(claim: m.EvidenceClaim) -> str:
        return pages[claim.page_id].document_version_id

    def cited(version_id: str, predicate: str, subject: str) -> tuple[str, ...]:
        return tuple(
            c.id
            for c in claims.values()
            if (c.predicate, c.subject_key) == (predicate, subject) and version_of(c) == version_id
        )

    # --- parts -----------------------------------------------------------------------------------
    revisions, parts = rows(m.PartRevision), {}
    for part in rows(m.Part).values():
        own = {r.id: r for r in revisions.values() if r.part_id == part.id}
        code = family_code[part.product_family_id]
        parts[code, part.part_number] = f.Part(
            code,
            part.part_number,
            tuple(
                f.Revision(
                    r.revision_code,
                    LifecycleStatus(r.lifecycle_status),
                    r.valid_from,
                    r.valid_to,
                    sources[version_of(claims[r.evidence_id])],
                    r.evidence_id,
                )
                for r in own.values()
            ),
            tuple(
                f.Supersession(
                    own[s.new_revision_id].revision_code,
                    own[s.previous_revision_id].revision_code,
                    s.evidence_id,
                )
                for s in rows(m.PartRevisionSupersession).values()
                if s.new_revision_id in own
            ),
        )

    def part_key(part_id: str) -> tuple[str, str]:
        part = rows(m.Part)[part_id]
        return family_code[part.product_family_id], part.part_number

    # --- change notices --------------------------------------------------------------------------
    notices = {}
    for n in rows(m.ChangeNotice).values():
        items = []
        for i in rows(m.ChangeNoticeItem).values():
            if i.change_notice_id != n.id:
                continue
            new, previous = revisions[i.new_revision_id], revisions[i.previous_revision_id]
            if new.part_id != previous.part_id:
                raise ValueError(f"{i.id} replaces a revision with one of a different part")
            _, number = part_key(new.part_id)
            r = rows(m.SerialRange)[i.serial_range_id] if i.serial_range_id else None
            serials = (
                f.SerialRange(r.start_value, r.end_value, tuple((a, b) for a, b in r.exclusions))
                if r
                else None
            )
            evidence = (i.evidence_id, *cited(n.document_version_id, "PROHIBITS_REVISION", number))
            items.append(f.NoticeItem(number, previous.revision_code, new.revision_code, serials, evidence))
        notices[n.change_ref] = f.Notice(
            n.change_ref,
            family_code[n.product_family_id],
            n.status,
            n.effective_date,
            sources[n.document_version_id],
            tuple(items),
            cited(n.document_version_id, "EFFECTIVE_FROM", n.change_ref),
            cited(n.document_version_id, "EXCLUDES_SERIALS", n.change_ref),
        )

    # --- what each source says is fitted -----------------------------------------------------------
    listings: list[f.Listing] = []

    for n in notices.values():
        for claim in claims.values():
            if (
                n.status == "APPROVED"
                and claim.predicate == "RETAINS_REVISION"
                and version_of(claim) == n.source.version_id
            ):
                o = claim.object
                serials = f.SerialRange(o.get("serial_from"), o.get("serial_to"))
                listings.append(
                    f.Listing(
                        n.family,
                        claim.subject_key,
                        o["revision"],
                        None,
                        serials,
                        False,
                        n.source,
                        (claim.id,),
                    )
                )

    for b in rows(m.BomItem).values():
        child = revisions[b.child_revision_id]
        listings.append(
            f.Listing(
                *part_key(child.part_id),
                child.revision_code,
                b.quantity,
                f.SerialRange(b.serial_from),
                True,
                sources[b.document_version_id],
                (b.evidence_id,),
            )
        )

    for claim in claims.values():
        if claim.predicate != "CATALOG_LISTS_REVISION":
            continue
        o = claim.object
        families = [code for code, number in parts if number == claim.subject_key]
        if len(families) != 1:  # catalog claims do not name a family, so the part number must settle it
            raise ValueError(f"{claim.id}: {claim.subject_key} matches {len(families)} parts")
        listings.append(
            f.Listing(
                families[0],
                claim.subject_key,
                o["revision"],
                o["quantity"],
                f.SerialRange(o["serial_from"], o.get("serial_to")),
                True,
                sources[version_of(claim)],
                (claim.id,),
            )
        )

    # --- service procedures ------------------------------------------------------------------------
    procedures = []
    for p in rows(m.Procedure).values():
        source = sources[p.document_version_id]
        steps = {s.id: s for s in rows(m.ProcedureStep).values() if s.procedure_id == p.id}
        links = [x for x in rows(m.ProcedurePartLink).values() if x.procedure_step_id in steps]
        scope_ids = cited(p.document_version_id, "APPLIES_TO", p.procedure_ref)
        scope = next((claims[c].object for c in scope_ids), {})
        serials = None
        if scope.get("serial_from") or scope.get("serial_to"):
            serials = f.SerialRange(scope.get("serial_from"), scope.get("serial_to"))
        # A manual belongs to the family of the parts it names.
        families = {part_key(x.part_id)[0] for x in links}
        if len(families) != 1:
            raise ValueError(f"{p.id} names parts from {len(families)} product families")
        (family,) = families
        for x in links:
            own_range = f.SerialRange(x.stated_serial_from) if x.stated_serial_from else None
            revision = revisions[x.part_revision_id].revision_code if x.part_revision_id else None
            if x.relation_type == PartRelation.REMOVES:
                revision = None  # taking a revision out does not say to fit it
            listings.append(
                f.Listing(
                    *part_key(x.part_id),
                    revision,
                    x.stated_quantity,
                    own_range or serials,
                    own_range is not None,
                    source,
                    (steps[x.procedure_step_id].evidence_id, *scope_ids),
                )
            )
        called = {ref for s in steps.values() for ref in _CALLED_PROCEDURE.findall(s.instruction_text)}
        procedures.append(
            f.Procedure(
                family,
                p.procedure_ref,
                source,
                serials,
                tuple(sorted({part_key(x.part_id)[1] for x in links})),
                tuple(sorted(called - {p.procedure_ref})),
                scope_ids,
            )
        )

    return f.Facts(
        policy,
        {x.code: f.Family(x.code, x.serial_pattern) for x in rows(m.ProductFamily).values()},
        tuple(sources.values()),
        parts,
        notices,
        tuple(listings),
        tuple(procedures),
    )
