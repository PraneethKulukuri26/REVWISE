"""Run all gold cases through the agent with one model, and store every answer.

    uv run python -m packages.evaluation.benchmark --provider rules
    uv run python -m packages.evaluation.benchmark --provider ollama --workers 1

A run can be interrupted and continued with --resume RUN_ID. The cases are answered from a separate copy of
the sample documents, so nothing published elsewhere can influence the result.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from packages.access import Caller
from packages.agent.answer import CHECKS_VERSION, SubmittedAnswer, ToolRecord
from packages.agent.loop import READ_TOOLS, Limits, investigate
from packages.agent.prompt import PROMPT_VERSION, SYSTEM
from packages.agent.provider import ModelProblem, ModelProvider
from packages.agent.runner import model_named, provider_named, settings_of
from packages.config import database_url, model_dir, storage_dir
from packages.contracts.enums import BenchmarkState, Role
from packages.contracts.evaluation import GOLD_SETS, GoldCase, load_gold_set
from packages.domain import models as m
from packages.domain.corpus import EXTRACTOR_VERSION, Corpus
from packages.domain.db import tenant_session
from packages.domain.seed_demo import load_corpus
from packages.evaluation.grading import grade, summarise
from packages.ingestion.storage import Storage
from packages.mcp_server.server import create_server
from packages.retrieval.embedding import Embedder, LocalEmbedder
from packages.retrieval.index import reindex
from packages.rules import RULE_SET_VERSION
from packages.tools.service import ToolContext

log = logging.getLogger(__name__)
TENANT = "tn_benchmark"
PROVIDERS = ("rules", "ollama", "anthropic", "gemini", "claude-agent-sdk", "claude-code")
# The same work limits for every model. Only the waiting time differs, because a local model is slower.
LIMITS = {"ollama": Limits(model_seconds=600, total_seconds=1800)}
WORKERS = {"rules": 4, "ollama": 1, "anthropic": 5, "gemini": 2, "claude-agent-sdk": 3, "claude-code": 5}


# The model never got to answer. Everything else, such as taking too long, counts as a missing answer.
NO_FAULT_OF_THE_ANSWER = ("MODEL_UNAVAILABLE", "MODEL_BUSY", "MODEL_NOT_CONFIGURED")
GIVE_UP_AFTER = 3


def versions(embedder: Embedder | None, gold_set: str = "development") -> dict[str, Any]:
    """Everything that must stay the same for two runs to be comparable."""
    gold = load_gold_set(GOLD_SETS[gold_set])
    tools = asyncio.run(create_server(lambda: None, only=READ_TOOLS).list_tools())
    schemas = [[t.name, t.description, t.input_schema] for t in tools] + [SubmittedAnswer.model_json_schema()]
    return {
        "purpose": gold.purpose,
        "gold_set": gold.dataset_version,
        "gold_set_reviewed": gold.frozen,
        "corpus": gold.corpus_version,
        "claims": EXTRACTOR_VERSION,
        "rules": RULE_SET_VERSION,
        "checks": CHECKS_VERSION,
        "prompt": f"{PROMPT_VERSION}-{_short(SYSTEM)}",
        "tools": _short(json.dumps(schemas, sort_keys=True)),
        "embedding_model": embedder.name if embedder else None,
    }


def _short(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def queue_run(
    session: Session,
    tenant_id: str,
    provider: str,
    embedder: Embedder | None,
    state: BenchmarkState = BenchmarkState.QUEUED,
    gold_set: str = "development",
) -> m.BenchmarkRun:
    run = m.BenchmarkRun(
        tenant_id=tenant_id,
        id=f"bm_{uuid4().hex}",
        state=state,
        provider=provider,
        model=model_named(provider),
        versions=versions(embedder, gold_set),
    )
    session.add(run)
    session.flush()
    return run


def prepare(engine: Engine, storage: Storage, embedder: Embedder | None) -> Corpus:
    """Reset the benchmark's own copy of the sample documents."""
    corpus = Corpus(tenant={"id": TENANT, "name": "Benchmark (frozen sample documents)"})
    with Session(engine) as session, session.begin():
        load_corpus(session, corpus)
    reindex(engine, storage, embedder, only_tenant=TENANT)
    return corpus


def run_benchmark(
    engine: Engine,
    storage: Storage,
    embedder: Embedder | None,
    tenant_id: str,
    run_id: str,
    workers: int | None = None,
    provider_for: Any = None,
) -> None:
    """Answer the cases that have no result yet, so that an interrupted run can be continued.

    A model that cannot be reached, for example because a plan's limit is used up, has not given a wrong
    answer. Such cases stay open, and after a few of them the run stops instead of asking on.
    """
    with tenant_session(engine, tenant_id) as session:
        run = session.get_one(m.BenchmarkRun, (tenant_id, run_id))
        gold_set = run.versions["purpose"]
        if run.versions != versions(embedder, gold_set):
            run.state, run.finished_at = BenchmarkState.FAILED, datetime.now(UTC)
            run.error_message = "The instructions, tools or data have changed since this run was started."
            return
        run.state, run.started_at = BenchmarkState.RUNNING, run.started_at or datetime.now(UTC)
        provider_name = run.provider
        done = set(
            session.scalars(select(m.BenchmarkResult.case_id).where(m.BenchmarkResult.run_id == run_id))
        )
    prepare(engine, storage, embedder)
    places = _places(engine)
    make = provider_for or (lambda case, context: provider_named(provider_name, case.question, context))
    limits = LIMITS.get(provider_name, Limits())

    unreachable: list[str] = []

    def answer(case: GoldCase) -> None:
        if len(unreachable) >= GIVE_UP_AFTER:
            return
        result = _answer(engine, embedder, case, make, limits, places)
        if (error := result["grades"]["error"]) in NO_FAULT_OF_THE_ANSWER:
            unreachable.append(case.id)
            log.info("%s was not answered: %s", case.id, error)
            return
        with tenant_session(engine, tenant_id) as session:
            session.add(
                m.BenchmarkResult(tenant_id=tenant_id, id=f"br_{uuid4().hex}", run_id=run_id, **result)
            )
        log.info("%s %s: %s", case.id, "passed" if result["passed"] else "FAILED", result["status"])

    waiting = [c for c in load_gold_set(GOLD_SETS[gold_set]).cases if c.id not in done]
    with ThreadPoolExecutor(workers or WORKERS.get(provider_name, 1)) as pool:
        list(pool.map(answer, waiting))
    with tenant_session(engine, tenant_id) as session:
        run = session.get_one(m.BenchmarkRun, (tenant_id, run_id))
        results = session.scalars(select(m.BenchmarkResult).where(m.BenchmarkResult.run_id == run_id)).all()
        if unreachable:
            open_cases = len(load_gold_set(GOLD_SETS[gold_set]).cases) - len(results)
            run.state, run.finished_at = BenchmarkState.FAILED, datetime.now(UTC)
            run.error_message = f"The model could not be reached. {open_cases} questions are still open."
            return
        run.error_message = None
        run.metrics = summarise(results, provider_name) | {"model_settings": settings_of(provider_name)}
        run.state = BenchmarkState.COMPLETED
        run.finished_at = datetime.now(UTC)


def _answer(
    engine: Engine,
    embedder: Embedder | None,
    case: GoldCase,
    make: Any,
    limits: Limits,
    places: dict[str, tuple],
) -> dict[str, Any]:
    context = case.context.model_dump(exclude_none=True) | {"as_of_date": case.as_of_date.isoformat()}
    ctx = ToolContext(
        engine, embedder, Caller("benchmark", TENANT, Role.VIEWER), as_of=case.as_of_date,
        product_family=context.get("product_family"), investigation_id=f"benchmark-{case.id}",
    )  # fmt: skip
    calls: list[dict[str, Any]] = []

    def store(record: ToolRecord, is_error: bool, ms: int) -> None:
        error = (record.envelope.get("error") or {}).get("code")
        calls.append({"tool": record.tool, "input": record.arguments, "status": record.status,
                      "is_error": is_error, "error": error, "ms": ms})  # fmt: skip

    started = time.monotonic()
    error = None
    try:
        provider: ModelProvider = make(case, context)
        outcome = asyncio.run(
            investigate(ctx, provider, case.question, context, case.as_of_date, True, store, limits)
        )
        answer, usage, model_id = outcome.answer, asdict(outcome.usage), outcome.model_id
        rejections, error = outcome.rejections, outcome.error_code
    except ModelProblem as problem:
        answer, usage, model_id, rejections, error = None, {}, None, [], problem.code
    graded = grade(case, answer, places)
    return {
        "case_id": case.id,
        "family": case.family,
        "passed": graded.passed,
        "expected_status": case.expected_status.value,
        "status": answer["status"] if answer else "PROCESSING_ERROR",
        "grades": graded.grades | {"rejections": rejections, "error": error},
        "answer": answer,
        "tool_calls": calls,
        "model_id": model_id,
        "usage": usage,
        "latency_ms": int((time.monotonic() - started) * 1000),
    }


def _places(engine: Engine) -> dict[str, tuple]:
    """Where each claim and passage stands, so that two ids for the same words count as the same."""
    found: dict[str, tuple] = {}
    with tenant_session(engine, TENANT) as session:
        for claim, page in session.execute(
            select(m.EvidenceClaim, m.DocumentPage).join(
                m.DocumentPage, m.DocumentPage.id == m.EvidenceClaim.page_id
            )
        ):
            found[claim.id] = (page.document_version_id, page.number, claim.quote)
        for chunk in session.scalars(select(m.EvidenceChunk)):
            same = [found[i] for i in chunk.evidence_ids if i in found]
            found[chunk.id] = same[0] if same else (chunk.run_id, chunk.page_id, chunk.quote)
    return found


def next_queued(engine: Engine) -> tuple[str, str] | None:
    """The oldest waiting run. An interrupted one is continued with --resume."""
    with Session(engine) as session:
        row = session.execute(
            select(m.BenchmarkRun.tenant_id, m.BenchmarkRun.id)
            .where(m.BenchmarkRun.state == BenchmarkState.QUEUED)
            .order_by(m.BenchmarkRun.created_at)
            .limit(1)
        ).one_or_none()
    return tuple(row) if row else None


def export(engine: Engine, tenant_id: str) -> dict[str, Any]:
    """The latest finished run per model and question set, without anything that identifies a user."""
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    with tenant_session(engine, tenant_id) as session:
        for run in session.scalars(
            select(m.BenchmarkRun)
            .where(m.BenchmarkRun.state == BenchmarkState.COMPLETED)
            .order_by(m.BenchmarkRun.created_at)
        ):
            results = session.scalars(
                select(m.BenchmarkResult)
                .where(m.BenchmarkResult.run_id == run.id)
                .order_by(m.BenchmarkResult.case_id)
            )
            found[run.provider, run.model, run.versions.get("purpose", "development")] = {
                "model": run.model,
                "provider": run.provider,
                "finished_at": run.finished_at.isoformat(),
                "versions": run.versions,
                "metrics": run.metrics,
                "cases": [
                    {
                        "case_id": r.case_id,
                        "passed": r.passed,
                        "expected_status": r.expected_status,
                        "status": r.status,
                        "grades": r.grades,
                        "summary": (r.answer or {}).get("summary"),
                        "seconds": round(r.latency_ms / 1000, 1),
                    }
                    for r in results
                ],
            }
    return {"runs": list(found.values())}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", choices=PROVIDERS, default="rules")
    parser.add_argument(
        "--compare", nargs="+", choices=PROVIDERS, metavar="PROVIDER",
        help="run both question sets for each of these, one after the other, on the current version",
    )  # fmt: skip
    parser.add_argument("--unreviewed", action="store_true", help="compare without reviewed answers")
    parser.add_argument("--set", choices=sorted(GOLD_SETS), default="development", dest="gold_set")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--tenant", default="tn_hydraflow", help="the tenant that will see the results")
    parser.add_argument("--resume", metavar="RUN_ID")
    parser.add_argument("--export", metavar="FILE", help="write the latest results to a file and stop")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    log.setLevel(logging.INFO)
    engine, embedder = create_engine(database_url(), pool_size=15), LocalEmbedder(model_dir())
    if args.export:
        text = json.dumps(export(engine, args.tenant), indent=1, ensure_ascii=False)
        Path(args.export).write_text(text + "\n", encoding="utf-8", newline="\n")
        return
    if args.compare:
        if not args.unreviewed and not all(load_gold_set(p).frozen for p in GOLD_SETS.values()):
            parser.error("The expected answers are not reviewed. See packages/evaluation/label_review.py.")
        for provider in args.compare:
            for gold_set in GOLD_SETS:
                _run(engine, embedder, args.tenant, provider, gold_set, args.workers)
        return
    _run(engine, embedder, args.tenant, args.provider, args.gold_set, args.workers, args.resume)


def _run(
    engine: Engine, embedder: Embedder, tenant: str, provider: str, gold_set: str, workers: int | None,
    run_id: str | None = None,
) -> None:  # fmt: skip
    if run_id is None:
        with tenant_session(engine, tenant) as session:
            run_id = queue_run(session, tenant, provider, embedder, BenchmarkState.RUNNING, gold_set).id
    print("run", run_id, provider, gold_set, flush=True)
    run_benchmark(engine, Storage(storage_dir()), embedder, tenant, run_id, workers)
    with tenant_session(engine, tenant) as session:
        run = session.get_one(m.BenchmarkRun, (tenant, run_id))
        print(run.state, run.error_message or json.dumps(run.metrics, indent=1))


if __name__ == "__main__":
    main()
