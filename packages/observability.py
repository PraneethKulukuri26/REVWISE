"""One JSON object per log line, with the same field names everywhere (guide 11.4).

Never log a question, an answer, document text, a token or a key. Tenants appear only as a short hash.
"""

import hashlib
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

log = logging.getLogger("revwise.request")


class JsonLines(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
            **getattr(record, "fields", {}),
        }
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False, default=str)


def set_up_logging() -> None:
    """Does nothing if logging was already set up, for example by a test runner."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLines())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    for chatty in ("httpx", "httpx2", "mcp", "httpcore"):
        logging.getLogger(chatty).setLevel(logging.WARNING)


def event(logger: logging.Logger, name: str, tenant_id: str | None = None, **fields: Any) -> None:
    if tenant_id:
        fields = {"tenant": hashlib.sha256(tenant_id.encode()).hexdigest()[:12]} | fields
    logger.info(name, extra={"fields": {k: v for k, v in fields.items() if v is not None}})


class LogRequests:
    """Log every API request with an id that is also returned in the X-Request-ID header."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        request_id, started, status = uuid4().hex, time.monotonic(), 500
        state = scope.setdefault("state", {})

        async def answer(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = message | {"headers": [*message["headers"], (b"x-request-id", request_id.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, answer)
        finally:
            caller, route = state.get("caller"), scope.get("route")
            event(
                log,
                "request",
                caller and caller.tenant_id,
                request_id=request_id,
                actor_id=caller and caller.user_id,
                service="api",
                method=scope["method"],
                # The pattern, not the address, so that nothing a user typed ends up in the log.
                route=getattr(route, "path", "unknown"),
                status=status,
                error_code=state.get("error_code"),
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
