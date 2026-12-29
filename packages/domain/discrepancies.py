"""Keep a list of everything the current documents disagree about, without anyone having to ask.

The list is brought up to date whenever a document is published or withdrawn, and once a day, because a
change notice can take effect overnight. There is one entry per part and topic. It stays the same entry while
only some of the documents have been corrected, and it closes by itself once they agree.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.domain import models as m
from packages.domain.facts_loader import load_facts
from packages.rules.assessment import Attribute, Conflict, Statement, find_conflicts
from packages.rules.facts import Facts

SHOWN_MACHINES = 50
Key = tuple[str, str, str]  # product family, part, topic


@dataclass(frozen=True)
class Checked:
    opened: int
    closed: int
    open: int


def one_at_a_time(session: Session, tenant_id: str) -> None:
    """Publishing and checking must not see each other's half-done work. Held until the transaction ends."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"publish:{tenant_id}", 0))))


def today_for(tenant: m.Tenant) -> date:
    return datetime.now(ZoneInfo(tenant.config.get("timezone", "UTC"))).date()


def check_documents(session: Session, tenant_id: str, day: date | None = None) -> Checked:
    """Compare what all current documents say about every part, and update the list."""
    tenant = session.get_one(m.Tenant, tenant_id)
    if "source_authority" not in tenant.config:
        return Checked(0, 0, 0)
    one_at_a_time(session, tenant_id)
    found = disagreements(session, tenant_id, day or today_for(tenant))
    now = datetime.now(UTC)
    still_open = select(m.Discrepancy).where(
        m.Discrepancy.tenant_id == tenant_id, m.Discrepancy.resolved_at.is_(None)
    )
    known = {(d.product_family, d.part_number, d.attribute): d for d in session.scalars(still_open)}
    for key, details in found.items():
        entry = known.get(key)
        if entry is None:
            family, part, topic = key
            session.add(
                m.Discrepancy(
                    tenant_id=tenant_id,
                    id=f"dc_{uuid4().hex}",
                    product_family=family,
                    part_number=part,
                    attribute=topic,
                    details=details,
                    first_seen_at=now,
                    changed_at=now,
                )
            )
        elif entry.details != details:
            entry.details, entry.changed_at = details, now
    closed = [d for key, d in known.items() if key not in found]
    for d in closed:
        d.resolved_at = now
    session.flush()
    return Checked(len(found.keys() - known.keys()), len(closed), len(found))


def disagreements(session: Session, tenant_id: str, day: date) -> dict[Key, dict[str, Any]]:
    facts = load_facts(session, tenant_id)
    machines = defaultdict(list)
    rows = session.execute(
        select(m.ProductFamily.code, m.Machine.serial)
        .join(m.Machine, m.Machine.product_family_id == m.ProductFamily.id)
        .where(m.ProductFamily.tenant_id == tenant_id, m.Machine.tenant_id == tenant_id)
        .order_by(m.Machine.serial)
    )
    for family, serial in rows:
        machines[family].append(serial)

    found: dict[Key, dict[str, Any]] = {}
    for family, part in sorted(facts.parts):
        topics: dict[str, list[Conflict]] = defaultdict(list)
        for conflict in find_conflicts(facts, family, part, None, day):
            topics[conflict.attribute.value].append(conflict)
        if not topics:
            continue
        affected = defaultdict(list)
        for serial in machines[family]:
            for topic in {c.attribute.value for c in find_conflicts(facts, family, part, serial, day)}:
                affected[topic].append(serial)
        for topic, conflicts in topics.items():
            found[family, part, topic] = _details(facts, conflicts, affected[topic])
    return found


def _details(facts: Facts, conflicts: list[Conflict], machines: list[str]) -> dict[str, Any]:
    """Which document says what. A source differs if it contradicts the highest-ranked one, which need not be
    right: the rank only says where to look first (docs/decisions.md, D1)."""
    statements: dict[Statement, bool] = {}
    for conflict in conflicts:
        leading = [s for s in conflict.statements if s.source == conflict.statements[0].source]
        for s in conflict.statements:
            statements[s] = statements.get(s, False) or contradicts(s, leading, conflict.attribute)
    ordered = sorted(statements, key=lambda s: (facts.policy.rank(s.source), s.source.version_id, s.value))
    return {
        "statements": [
            {
                "says": s.value,
                "document_id": s.source.version_id,
                "evidence_ids": list(s.evidence_ids),
                "differs": statements[s],
            }
            for s in ordered
        ],
        "machines": machines[:SHOWN_MACHINES],
        "machine_count": len(machines),
    }


def contradicts(statement: Statement, leading: list[Statement], topic: Attribute) -> bool:
    if topic is not Attribute.REVISION:
        return statement.value not in {s.value for s in leading}
    fits, forbids = {s.fits for s in leading} - {None}, {s.forbids for s in leading} - {None}
    if statement.fits:
        return statement.fits in forbids or bool(fits) and statement.fits not in fits
    return statement.forbids in fits
