"""Each test file gets its own throwaway database, so files can run at the same time."""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from apps.api.main import create_app
from apps.worker.main import run_once
from packages.config import database_url
from packages.contracts.enums import Role
from packages.domain.corpus import Corpus
from packages.domain.create_token import create_token
from packages.domain.seed_demo import seed, set_up_tenant
from packages.ingestion.storage import Storage
from tests.integration.helpers import FakeEmbedder


@pytest.fixture(scope="module")
def alembic_config(request: pytest.FixtureRequest) -> Iterator[Config]:
    name = f"revwise_{request.module.__name__.rsplit('.', 1)[-1]}"
    admin = create_engine(database_url(), isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 5})
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        c.execute(text(f"CREATE DATABASE {name}"))
    config = Config("alembic.ini")
    config.attributes["url"] = make_url(database_url()).set(database=name)
    yield config
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


@pytest.fixture(scope="module")
def engine(alembic_config: Config) -> Iterator[Engine]:
    command.upgrade(alembic_config, "head")
    engine = create_engine(alembic_config.attributes["url"])
    with Session(engine) as session, session.begin():
        seed(session)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def storage(tmp_path_factory) -> Storage:
    return Storage(tmp_path_factory.mktemp("storage"))


@pytest.fixture(scope="module")
def connect(engine: Engine, storage: Storage):
    app = create_app(engine, storage, FakeEmbedder())

    def client(tenant: str, role: Role = Role.ENGINEER) -> TestClient:
        with Session(engine) as session, session.begin():
            token = create_token(session, tenant, role, "Test")
        return TestClient(app, headers={"Authorization": f"Bearer {token}"})

    return client


@pytest.fixture
def tenant(engine: Engine, request) -> str:
    """A new, empty tenant for each test."""
    name = f"tn_{abs(hash(request.node.nodeid))}"
    with Session(engine) as session, session.begin():
        set_up_tenant(session, Corpus(), name, name)
    return name


@pytest.fixture
def work(engine: Engine, storage: Storage):
    def drain() -> None:
        while run_once(engine, storage, FakeEmbedder()):
            pass

    return drain
