"""Process queued files and investigations, apart from the API so that a bad file cannot take it down.

Several workers can run at once.

uv run python -m apps.worker.main          # keep running
uv run python -m apps.worker.main --once   # empty the queue, then stop
"""

import argparse
import logging
import time
from datetime import UTC, date, datetime
from threading import Thread

from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session

from packages.agent.runner import run_next
from packages.config import database_url, model_dir, storage_dir
from packages.contracts.enums import BenchmarkState, RunState
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.domain.discrepancies import check_documents, today_for
from packages.evaluation.benchmark import next_queued, run_benchmark
from packages.ingestion.processing import process
from packages.ingestion.storage import Storage
from packages.observability import event, set_up_logging
from packages.retrieval.embedding import Embedder, LocalEmbedder

MAX_ATTEMPTS = 3
log = logging.getLogger("revwise.worker")


def _take_next(engine: Engine) -> tuple[str, str] | None:
    """Count the attempt before starting, so a file that kills the worker is not retried forever."""
    with Session(engine) as session, session.begin():
        run = session.scalar(
            select(m.ExtractionRun)
            .where(m.ExtractionRun.state == RunState.RECEIVED)
            .order_by(m.ExtractionRun.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run is None:
            return None
        if run.attempts >= MAX_ATTEMPTS:
            run.state, run.error_code = RunState.PROCESSING_ERROR, "TOO_MANY_ATTEMPTS"
            run.error_message = "Processing stopped unexpectedly several times."
            run.finished_at = datetime.now(UTC)
        else:
            run.attempts += 1
        return run.tenant_id, run.id


def run_once(engine: Engine, storage: Storage, embedder: Embedder | None = None) -> bool:
    """Process one file. Returns False if nothing was waiting."""
    taken = _take_next(engine)
    if taken is None:
        return False
    tenant_id, run_id = taken
    with tenant_session(engine, tenant_id) as session:
        run = session.scalar(
            select(m.ExtractionRun)
            .where(m.ExtractionRun.id == run_id, m.ExtractionRun.state == RunState.RECEIVED)
            .with_for_update(skip_locked=True)
        )
        if run is not None:
            process(session, storage, run, embedder)
            log_run(session, run)
    return True


def log_run(session: Session, run: m.ExtractionRun) -> None:
    pages = select(m.DocumentPage.id).where(m.DocumentPage.run_id == run.id)
    claims = select(func.count(), func.min(m.EvidenceClaim.confidence)).where(
        m.EvidenceClaim.page_id.in_(pages)
    )
    count, lowest = session.execute(claims).one()
    earlier = select(func.count()).where(
        m.ExtractionRun.document_version_id == run.document_version_id,
        m.ExtractionRun.created_at < run.created_at,
    )
    event(
        log,
        "document_read",
        run.tenant_id,
        service="worker",
        run_id=run.id,
        status=run.state,
        error_code=run.error_code,
        pages=session.scalar(select(func.count()).select_from(pages.subquery())),
        scanned_pages=session.scalar(
            select(func.count()).where(m.DocumentPage.run_id == run.id, m.DocumentPage.pieces.is_not(None))
        ),
        claims=count,
        lowest_confidence=lowest,
        findings=len(run.findings or ()),
        reprocess_count=session.scalar(earlier),
        since_upload_ms=int((run.finished_at - run.created_at).total_seconds() * 1000),
    )


def check_all_documents(engine: Engine, done: dict[str, date]) -> None:
    """Once a day and tenant, because a change notice can take effect overnight."""
    with Session(engine) as session:
        tenants = session.scalars(select(m.Tenant).where(m.Tenant.status == "ACTIVE")).all()
        due = {t.id: today_for(t) for t in tenants if done.get(t.id) != today_for(t)}
    for tenant_id, today in due.items():
        done[tenant_id] = today  # also if it fails, so that one tenant's bad data cannot block the worker
        started = time.monotonic()
        try:
            with tenant_session(engine, tenant_id) as session:
                result = check_documents(session, tenant_id)
        except Exception:
            log.exception("the daily check of the documents failed")
            continue
        event(
            log,
            "documents_checked",
            tenant_id,
            service="worker",
            opened=result.opened,
            closed=result.closed,
            open=result.open,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )


def _benchmark(engine: Engine, storage: Storage, embedder: Embedder, tenant_id: str, run_id: str) -> None:
    try:
        run_benchmark(engine, storage, embedder, tenant_id, run_id)
    except Exception:
        log.exception("benchmark %s failed", run_id)
        with tenant_session(engine, tenant_id) as session:
            run = session.get_one(m.BenchmarkRun, (tenant_id, run_id))
            run.state, run.finished_at = BenchmarkState.FAILED, datetime.now(UTC)
            run.error_message = "The benchmark stopped unexpectedly."


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true")
    once = parser.parse_args().once
    set_up_logging()
    engine, storage = create_engine(database_url(), pool_pre_ping=True), Storage(storage_dir())
    embedder = LocalEmbedder(model_dir())
    log.info("worker started")
    benchmark: Thread | None = None
    checked: dict[str, date] = {}
    next_look = 0.0  # at the date
    while True:
        if time.monotonic() >= next_look:
            check_all_documents(engine, checked)
            next_look = time.monotonic() + 60
        # A benchmark takes minutes to hours, so it runs beside the normal work, one at a time.
        if not (benchmark and benchmark.is_alive()) and (waiting := next_queued(engine)):
            if once:
                run_benchmark(engine, storage, embedder, *waiting)
            else:
                benchmark = Thread(target=_benchmark, args=(engine, storage, embedder, *waiting), daemon=True)
                benchmark.start()
        if not (run_once(engine, storage, embedder) or run_next(engine, embedder)):
            if once:
                return
            time.sleep(0.5)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
