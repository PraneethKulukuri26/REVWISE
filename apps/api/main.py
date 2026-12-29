"""REVWISE API.

uv run uvicorn apps.api.main:app --port 8000
"""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from apps.api.auth import signed_in
from apps.api.deliveries import router as deliveries_router
from apps.api.discrepancies import router as discrepancies_router
from apps.api.documents import router as documents_router
from apps.api.errors import ApiError
from apps.api.evaluations import router as evaluations_router
from apps.api.investigations import router as investigations_router
from apps.api.search import router as search_router
from apps.api.web import SecurityHeaders, add_web_interface
from packages.access import PERMISSIONS, Caller
from packages.config import database_url, max_upload_bytes, model_dir, storage_dir
from packages.domain import models as m
from packages.ingestion.storage import Storage
from packages.observability import LogRequests, set_up_logging
from packages.retrieval.embedding import Embedder, LocalEmbedder


class LimitBody:
    """Refuse oversized requests before the body is read."""

    def __init__(self, app: Any, limit: int) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["method"] in ("POST", "PUT", "PATCH"):
            headers = dict(scope["headers"])
            length = headers.get(b"content-length", b"")
            error = None
            if b"transfer-encoding" in headers or (length and not length.isdigit()):
                error = _error(411, "LENGTH_REQUIRED", "The request must state its length.")
            elif int(length or 0) > self.limit:
                error = _error(413, "TOO_LARGE", f"Files may be at most {self.limit // 1024**2} MB.")
            if error:
                await error(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _error(status: int, code: str, message: str, problems: list[str] | None = None) -> JSONResponse:
    detail = {"code": code, "message": message} | ({"problems": problems} if problems else {})
    return JSONResponse({"error": detail}, status)


def create_app(
    engine: Engine | None = None, storage: Storage | None = None, embedder: Embedder | None = None
) -> FastAPI:
    app = FastAPI(title="REVWISE", version="0.1.0", description="Fictional demo data only.")
    app.state.engine = engine or create_engine(database_url(), pool_pre_ping=True)
    app.state.storage = storage or Storage(storage_dir())
    app.state.embedder = embedder or LocalEmbedder(model_dir())
    app.add_middleware(LimitBody, limit=max_upload_bytes() + 64 * 1024)  # room for the form fields
    app.add_middleware(SecurityHeaders)
    app.add_middleware(LogRequests)  # added last, so it sees everything
    app.include_router(documents_router)
    app.include_router(search_router)
    app.include_router(investigations_router)
    app.include_router(evaluations_router)
    app.include_router(discrepancies_router)
    app.include_router(deliveries_router)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        request.state.error_code = error.code
        response = _error(error.status, error.code, error.message, error.problems)
        if error.status == 401:
            response.headers["WWW-Authenticate"] = "Bearer"
        return response

    @app.get("/api/v1/me")
    def me(caller: Annotated[Caller, Depends(signed_in)]) -> dict[str, Any]:
        """Who the token belongs to, so that the interface can hide what the role does not allow."""
        with Session(app.state.engine) as session:
            tenant = session.get_one(m.Tenant, caller.tenant_id)
            user = session.get_one(m.User, caller.user_id)
            return {
                "id": user.id,
                "name": user.display_name,
                "tenant": tenant.name,
                "role": caller.role,
                "permissions": sorted(PERMISSIONS[caller.role]),
            }

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    add_web_interface(app)  # last, because it answers every address that is left

    return app


set_up_logging()
app = create_app()
