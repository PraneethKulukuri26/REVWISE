"""Serve the built web interface from the API, so that both share one address."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from apps.api.errors import ApiError
from packages.config import ROOT

DIST = ROOT / "apps" / "web" / "dist"
_POLICY = (
    "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
_API_PAGES = ("/docs", "/redoc")  # these load their own scripts from elsewhere


class SecurityHeaders:
    """Browser protections on every response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = {
                    b"x-content-type-options": b"nosniff",
                    b"referrer-policy": b"no-referrer",
                    b"x-frame-options": b"DENY",
                }
                if not scope["path"].startswith(_API_PAGES):
                    headers[b"content-security-policy"] = _POLICY.encode()
                present = {name.lower() for name, _ in message["headers"]}
                added = [(name, value) for name, value in headers.items() if name not in present]
                message = {**message, "headers": [*message["headers"], *added]}
            await send(message)

        if scope["type"] == "http":
            await self.app(scope, receive, send_with_headers)
        else:
            await self.app(scope, receive, send)


def add_web_interface(app: FastAPI, dist: Path = DIST) -> None:
    """Only if it has been built. Addresses inside the interface all return its start page."""
    index = dist / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def page(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise ApiError(404, "NOT_FOUND", "Not found.")
        wanted = (dist / path).resolve()
        if path and wanted.is_file() and wanted.is_relative_to(dist.resolve()):
            return FileResponse(wanted)
        if not index.is_file():
            raise ApiError(404, "NOT_BUILT", "The web interface has not been built. See the README.")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
