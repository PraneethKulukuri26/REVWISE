"""Prepare the database: create or update the tables and, only the first time, load the demo data.

uv run python -m apps.setup
"""

import logging

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from packages.config import ROOT, database_url, model_dir, storage_dir
from packages.domain import models as m
from packages.domain.seed_demo import seed
from packages.ingestion.storage import Storage
from packages.retrieval.embedding import LocalEmbedder
from packages.retrieval.index import reindex


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")
    engine = create_engine(database_url())
    with Session(engine) as session, session.begin():
        first_time = session.scalar(select(m.Tenant.id).limit(1)) is None
        if first_time:
            seed(session)
    # Also completes a first start that was interrupted before the documents became searchable.
    with Session(engine) as session:
        unsearchable = session.scalar(select(m.EvidenceChunk.id).limit(1)) is None
    if unsearchable:
        count = reindex(engine, Storage(storage_dir()), LocalEmbedder(model_dir()))
        print(f"Made {count} documents searchable.")
    print("Ready. Create an access token with packages.domain.create_token.")


if __name__ == "__main__":
    main()
