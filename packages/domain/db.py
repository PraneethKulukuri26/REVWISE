"""Database sessions limited to one tenant."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

APP_ROLE = "revwise_app"  # created by migration 0003; it cannot bypass row-level security


def limit_to_tenant(session: Session, tenant_id: str) -> None:
    """Until the transaction ends, Postgres itself hides every other tenant's rows."""
    session.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
    session.execute(text("SELECT set_config('app.tenant_id', :id, true)"), {"id": tenant_id})


@contextmanager
def tenant_session(engine: Engine, tenant_id: str) -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as session, session.begin():
        limit_to_tenant(session, tenant_id)
        yield session
