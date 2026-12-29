"""Load the synthetic corpus into Postgres. Safe to run repeatedly.

    uv run python -m packages.domain.seed_demo

This resets the demo tenant, including files uploaded to it. The sandbox tenant is created empty and is
never reset. Users, access tokens and benchmark results are kept.
"""

from collections import Counter

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from packages.config import database_url
from packages.domain import models as m
from packages.domain.corpus import Corpus
from packages.domain.discrepancies import check_documents

SANDBOX = "tn_sandbox"
_KEPT = {"tenants", "users", "memberships", "api_tokens", "benchmark_runs", "benchmark_results"}


def seed(session: Session) -> Counter[str]:
    """Replace the demo tenant's documents and records; other tenants are never touched."""
    corpus = Corpus()
    counts = load_corpus(session, corpus)
    check_documents(session, corpus.tenant_id)
    set_up_tenant(session, corpus, SANDBOX, "Sandbox (empty)")
    return counts


def load_corpus(session: Session, corpus: Corpus) -> Counter[str]:
    """Make a tenant hold exactly this corpus."""
    tables = [t for t in m.Base.metadata.sorted_tables if t.name not in _KEPT]
    for table in reversed(tables):
        session.execute(delete(table).where(table.c.tenant_id == corpus.tenant_id))
    by_table = {table.name: [] for table in tables}
    for record in corpus.records:
        if isinstance(record, m.Tenant):
            session.merge(record)
        else:
            by_table[record.__tablename__].append(record)
    session.flush()
    for table in tables:  # parents before children
        session.add_all(by_table[table.name])
        session.flush()
    return Counter({name: len(rows) for name, rows in by_table.items()})


def set_up_tenant(session: Session, corpus: Corpus, id: str, name: str) -> None:
    """Give a tenant without documents the demo policy and product family, unless it has its own."""
    tenant = session.get(m.Tenant, id)
    if tenant is None:
        tenant = m.Tenant(id=id, name=name, status="ACTIVE", config={})
        session.add(tenant)
    tenant.config = tenant.config or corpus.seed["tenant"]["config"]
    session.flush()
    if session.scalar(select(m.ProductFamily.id).where(m.ProductFamily.tenant_id == id).limit(1)) is None:
        session.add(m.ProductFamily(tenant_id=id, **corpus.family))
        session.flush()


def main() -> None:
    engine = create_engine(database_url())
    with Session(engine) as session, session.begin():
        counts = seed(session)
    for table, count in counts.items():
        print(f"{table:32}{count:>5}")
    print("Run packages.retrieval.index next to make the documents searchable.")


if __name__ == "__main__":
    main()
