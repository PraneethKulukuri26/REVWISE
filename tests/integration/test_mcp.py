"""The MCP server on its own, used over HTTP and stdio by an ordinary MCP client."""

import asyncio
import os
import socket
import sys
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import Client, StdioServerParameters
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from packages.config import ROOT
from packages.contracts.enums import Role
from packages.domain import models as m
from packages.domain.create_token import create_token, token_hash
from packages.mcp_server.main import http_server
from tests.integration.helpers import FakeEmbedder

pytestmark = pytest.mark.integration
TOOLS = {
    "search_engineering_evidence",
    "get_part_revision_history",
    "check_serial_applicability",
    "find_affected_procedures",
    "detect_document_conflicts",
    "generate_impact_report",
    "create_engineering_review",
    "draft_dealer_notification",
}
SEAL = {"machine_serial": "PX40-1642", "part_number": "SEAL-204", "revision": "B"}


@pytest.fixture(scope="module")
def token(engine: Engine):
    def make(tenant: str = "tn_hydraflow", role: Role = Role.ENGINEER) -> str:
        with Session(engine) as session, session.begin():
            return create_token(session, tenant, role, "MCP test")

    return make


@pytest.fixture(scope="module")
def url(engine: Engine):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    address = f"http://127.0.0.1:{port}/mcp"
    app = http_server(engine, FakeEmbedder(), address).streamable_http_app(host="127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield address
    server.should_exit = True
    thread.join(5)


class Bearer(httpx2.Auth):
    def __init__(self, token: str) -> None:
        self.token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


def call(url: str, token: str, tool: str, arguments: dict):
    async def go():
        async with Client(url, auth=Bearer(token)) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(go())


def test_an_independent_client_can_find_and_use_the_tools(url, token):
    async def go():
        async with Client(url, auth=Bearer(token())) as client:
            tools = (await client.list_tools()).tools
            return tools, await client.call_tool("check_serial_applicability", SEAL)

    tools, result = asyncio.run(go())
    assert {t.name for t in tools} == TOOLS
    writes = {t.name for t in tools if not t.annotations.read_only_hint}
    assert writes == {"create_engineering_review", "generate_impact_report", "draft_dealer_notification"}
    envelope = result.structured_content
    assert not result.is_error and envelope["ok"]
    assert envelope["result"]["status"] == "REVIEW_REQUIRED"
    assert "ev_ecn-0241_supersession" in envelope["evidence_refs"]
    assert envelope["trace"]["rule_set_version"] == "ruleset-1"


def test_a_token_is_required(url, engine: Engine, token):
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        response = httpx2.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
        assert response.status_code == 401
    revoked = token()
    assert not call(url, revoked, "check_serial_applicability", SEAL).is_error
    with Session(engine) as session, session.begin():
        session.execute(
            update(m.ApiToken)
            .where(m.ApiToken.token_sha256 == token_hash(revoked))
            .values(expires_at=m.func.now())
        )
    with pytest.raises(BaseException):  # noqa: B017 - the client wraps the 401 in its own error group
        call(url, revoked, "check_serial_applicability", SEAL)


def test_tenants_and_roles_apply(url, token):
    other = call(url, token("tn_sandbox"), "get_part_revision_history", {"part_number": "SEAL-204"})
    assert other.is_error and other.structured_content["error"]["code"] == "NOT_FOUND"
    review = {"summary": "Please look at this", "investigation_id": "inv_x"}
    viewer = call(url, token(role=Role.VIEWER), "create_engineering_review", review)
    assert viewer.structured_content["error"]["code"] == "FORBIDDEN"
    engineer = call(url, token(), "create_engineering_review", review)
    assert engineer.structured_content["error"]["code"] == "NOT_FOUND"
    draft = call(url, token(), "draft_dealer_notification", {"review_case_id": "rc_x"})
    assert draft.structured_content["error"]["code"] == "FORBIDDEN"


def test_an_unexpected_failure_reveals_nothing(url, token, monkeypatch):
    def broken(*_, **__):
        raise RuntimeError("password=secret")

    monkeypatch.setattr("packages.tools.service.assess_revision", broken)
    result = call(url, token(), "check_serial_applicability", SEAL)
    assert result.structured_content["error"]["code"] == "TEMPORARY_FAILURE"
    assert "secret" not in str(result)


def test_a_host_can_start_the_server_itself(engine: Engine, token):
    environment = os.environ | {
        "DATABASE_URL": engine.url.render_as_string(hide_password=False),
        "REVWISE_TOKEN": token(),
    }
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "packages.mcp_server.main", "--stdio"], env=environment, cwd=ROOT
    )

    async def go():
        async with Client(server) as client:
            return await client.call_tool("check_serial_applicability", SEAL)

    assert asyncio.run(go()).structured_content["result"]["status"] == "REVIEW_REQUIRED"
