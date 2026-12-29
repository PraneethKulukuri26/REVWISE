"""Run the MCP server on its own, for any MCP host.

    uv run python -m packages.mcp_server.main            # HTTP on http://127.0.0.1:8100/mcp
    uv run python -m packages.mcp_server.main --stdio    # for a host that starts the server itself

HTTP callers send their REVWISE access token as a bearer token. With --stdio the token comes from the
REVWISE_TOKEN environment variable. Either way the token decides the tenant and the permissions.
"""

import argparse
import os
import sys

import anyio.to_thread
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import Engine, create_engine

from packages.access import PERMISSIONS, Caller, caller_for_token
from packages.config import database_url, model_dir
from packages.contracts.enums import Role
from packages.mcp_server.server import create_server
from packages.observability import set_up_logging
from packages.retrieval.embedding import Embedder, LocalEmbedder
from packages.tools.service import ToolContext, ToolProblem


class Tokens:
    """Accepts the same access tokens as the API."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    async def verify_token(self, token: str) -> AccessToken | None:
        caller = await anyio.to_thread.run_sync(caller_for_token, self.engine, token)
        if caller is None:
            return None
        return AccessToken(
            token=token,
            client_id=caller.user_id,
            subject=caller.user_id,
            scopes=sorted(PERMISSIONS[caller.role]),
            claims={"tenant_id": caller.tenant_id, "role": caller.role.value},
        )


def http_server(engine: Engine, embedder: Embedder | None, url: str) -> MCPServer:
    def context() -> ToolContext:
        token = get_access_token()
        if token is None or token.claims is None:
            raise ToolProblem("FORBIDDEN", "A valid access token is required.")
        caller = Caller(token.subject, token.claims["tenant_id"], Role(token.claims["role"]))
        return ToolContext(engine, embedder, caller)

    # Tokens come from packages.domain.create_token, so there is no sign-in page to point clients to.
    auth = AuthSettings(issuer_url=url, resource_server_url=url, validate_token_resource=False)
    return create_server(context, token_verifier=Tokens(engine), auth=auth)


def stdio_server(engine: Engine, embedder: Embedder | None, token: str) -> MCPServer:
    def context() -> ToolContext:
        caller = caller_for_token(engine, token)  # checked on every call, so revoking takes effect at once
        if caller is None:
            raise ToolProblem("FORBIDDEN", "REVWISE_TOKEN is missing, expired or revoked.")
        return ToolContext(engine, embedder, caller)

    return create_server(context)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stdio", action="store_true")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 inside a container")
    parser.add_argument("--public-port", type=int, help="the port clients use, if it is a different one")
    args = parser.parse_args()
    set_up_logging()
    engine, embedder = create_engine(database_url(), pool_pre_ping=True), LocalEmbedder(model_dir())
    if args.stdio:
        token = os.environ.get("REVWISE_TOKEN", "")
        if caller_for_token(engine, token) is None:
            sys.exit("Set REVWISE_TOKEN to a valid access token.")
        stdio_server(engine, embedder, token).run("stdio")
    else:
        port = args.public_port or args.port
        # Requests must name this machine, so that a web page elsewhere cannot reach the server by a trick
        # with its own domain name.
        names = [f"{host}:{port}" for host in ("127.0.0.1", "localhost")]
        allowed = TransportSecuritySettings(
            allowed_hosts=names, allowed_origins=[f"http://{n}" for n in names]
        )
        server = http_server(engine, embedder, f"http://127.0.0.1:{port}/mcp")
        server.run("streamable-http", host=args.host, port=args.port, transport_security=allowed)


if __name__ == "__main__":
    main()
