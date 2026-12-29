"""What the rules would see if a change notice were released exactly as it is written now.

Built only in memory, by the same code that publishing uses. Nothing is stored.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.contracts.enums import VersionStatus
from packages.domain import models as m
from packages.domain.facts_loader import facts_from_records
from packages.domain.records import Problems, RecordBuilder
from packages.rules.facts import Facts, Notice


@dataclass(frozen=True)
class DryRun:
    before: Facts  # without this notice, whether it is published or not
    after: Facts | None  # None if the notice does not fit the published documents, for the reasons given
    notice: Notice | None
    problems: tuple[str, ...] = ()


def release(session: Session, version: m.DocumentVersion, run: m.ExtractionRun, today: date) -> DryRun:
    """`run` is the reading of the notice to try. Any other version of the same notice is left out."""
    tenant = session.get_one(m.Tenant, version.tenant_id)

    def own(model: Any) -> list[Any]:
        return list(session.scalars(select(model).where(model.tenant_id == tenant.id)))

    documents, versions = own(m.Document), {v.id: v for v in own(m.DocumentVersion)}
    others = [
        r
        for r in own(m.ExtractionRun)
        if r.published and versions[r.document_version_id].document_id != version.document_id
    ]
    # Copies that belong to no session, so that nothing about them can be saved by accident.
    tried = _copy(
        version,
        status=VersionStatus.RELEASED,
        issued_at=min(version.issued_at or today, today),
        version_label=version.version_label or "draft",
    )
    tried_run = _copy(run, published=True)
    pages = {p.id: p for p in own(m.DocumentPage) if p.run_id in {run.id, *(r.id for r in others)}}
    claims = [c for c in own(m.EvidenceClaim) if c.page_id in pages]

    def facts(runs: list[m.ExtractionRun], used: list[m.DocumentVersion]) -> Facts:
        read = {r.id: r.document_version_id for r in runs}
        inside = {id: p for id, p in pages.items() if p.run_id in read}
        said = [(read[inside[c.page_id].run_id], c) for c in claims if c.page_id in inside]
        said.sort(key=lambda x: (x[0], pages[x[1].page_id].number, x[1].id))
        families = own(m.ProductFamily)
        records = RecordBuilder(tenant.id, families, documents, used, said).build()
        for r in records:
            if isinstance(r, m.ChangeNotice) and r.document_version_id == version.id:
                r.status, r.effective_date = "APPROVED", r.effective_date or today
        sources = [tenant, *families, *documents, *used, *runs, *inside.values(), *(c for _, c in said)]
        return facts_from_records([*sources, *records])

    used = [versions[r.document_version_id] for r in others]
    before = facts(others, used)
    try:
        after = facts([*others, tried_run], [*used, tried])
    except Problems as problem:
        return DryRun(before, None, None, tuple(problem.messages))
    notice = next((n for n in after.notices.values() if n.source.version_id == version.id), None)
    return DryRun(before, after, notice)


def _copy(record: Any, **changes: Any) -> Any:
    values = {c.key: getattr(record, c.key) for c in type(record).__table__.columns}
    return type(record)(**(values | changes))
