from alembic import context
from sqlalchemy import create_engine

from packages.config import database_url
from packages.domain.models import Base

if context.is_offline_mode():
    raise SystemExit("Offline migrations are not supported; start Postgres first.")

url = context.config.attributes.get("url") or database_url()
with create_engine(url).connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
