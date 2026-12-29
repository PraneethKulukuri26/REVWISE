# One image for the API with the web interface, the worker, the MCP server and the first-time setup.
FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/web/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN pip install --no-cache-dir uv==0.14.0
COPY pyproject.toml uv.lock ./
# "--extra agent-sdk" adds the Claude Agent SDK (about 160 MB) for MODEL_PROVIDER=claude-agent-sdk.
ARG EXTRAS=""
RUN uv sync --locked --no-dev --no-cache $EXTRAS
COPY LICENSE alembic.ini ./
COPY migrations/ migrations/
COPY fixtures/ fixtures/
COPY packages/ packages/
COPY apps/ apps/
COPY --from=web /web/dist apps/web/dist
# Files and models are kept in volumes, which take over this owner when they are first used.
RUN useradd --uid 10001 --no-create-home revwise && mkdir -p /data/storage /data/models && chown -R revwise /data
ENV STORAGE_DIR=/data/storage MODEL_DIR=/data/models HF_HOME=/data/models/.cache
USER revwise
EXPOSE 8000
CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
