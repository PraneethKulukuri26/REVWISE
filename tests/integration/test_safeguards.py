"""What protects a demo that other people can reach."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from fixtures.synthetic_oem.build_documents import DRAFTS
from packages.contracts.enums import Role
from packages.domain import models as m
from packages.domain.create_token import create_token
from packages.domain.tokens import listing, revoke
from packages.extraction.model import FileRejected
from packages.ingestion.malware import ScannerUnavailable
from tests.integration.helpers import API, send

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("problem", "status", "code"),
    [
        (FileRejected("MALWARE", "no"), 422, "MALWARE"),
        (ScannerUnavailable("down"), 503, "SCANNER_UNAVAILABLE"),
    ],
)
def test_a_refused_file_leaves_nothing_behind(connect, monkeypatch, engine: Engine, problem, status, code):
    def scan(data):
        raise problem

    monkeypatch.setattr("packages.ingestion.service.check_for_malware", scan)
    count = select(func.count()).select_from(m.DocumentVersion)
    with Session(engine) as session:
        before = session.scalar(count)
    refused = send(connect("tn_hydraflow"), "ECN-0262.pdf", (DRAFTS / "ECN-0262.pdf").read_bytes())
    assert (refused.status_code, refused.json()["error"]["code"]) == (status, code)
    with Session(engine) as session:
        assert session.scalar(count) == before


def test_the_daily_limit_counts_per_workspace_and_ends_after_a_day(connect, monkeypatch, engine, tenant):
    monkeypatch.setenv("MAX_QUESTIONS_PER_DAY", "2")
    client, body = connect(tenant), {"question": "Which seal fits this machine?"}
    ask = lambda c: c.post(f"{API}/investigations", json=body)  # noqa: E731
    assert [ask(client).status_code for _ in range(3)] == [202, 202, 429]
    assert ask(client).json()["error"]["code"] == "DAILY_LIMIT"
    monkeypatch.setenv("MAX_QUESTIONS_PER_DAY", "1")
    assert ask(connect("tn_sandbox")).status_code == 202  # another workspace
    with Session(engine) as session, session.begin():
        yesterday = datetime.now(UTC) - timedelta(hours=25)
        session.execute(
            update(m.Investigation).where(m.Investigation.tenant_id == tenant).values(created_at=yesterday)
        )
    assert ask(client).status_code == 202


def test_access_can_be_listed_and_taken_away(connect, engine: Engine, tenant):
    now = datetime.now(UTC)
    client = connect(tenant, Role.VIEWER)
    with Session(engine) as session, session.begin():
        secret = create_token(session, tenant, Role.ADMIN, "Old visitor", days=-1)
    assert client.get("/api/v1/me").status_code == 200
    with Session(engine) as session, session.begin():
        mine = {row[3]: row for row in listing(session, now) if row[1] == tenant}
        assert mine["Old visitor"][4] == "expired" and mine["Test"][2] == "VIEWER"
        assert secret not in str(mine)
        assert revoke(session, mine["Test"][0], now) == 1
        assert revoke(session, mine["Test"][0], now) == 0
    assert client.get("/api/v1/me").status_code == 401
