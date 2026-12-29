"""Start benchmark runs and read their results."""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.documents import Access, _access
from apps.api.errors import ApiError
from packages.contracts.enums import BenchmarkState
from packages.contracts.evaluation import GOLD_SETS, load_gold_set
from packages.domain import models as m
from packages.evaluation.benchmark import queue_run
from packages.evaluation.grading import cost

router = APIRouter(prefix="/api/v1/evaluations", tags=["evaluations"])
Read = Annotated[Access, _access("evaluations:read")]
Start = Annotated[Access, _access("evaluations:run")]


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # claude-code is left out: it uses one person's sign-in, so it is started by that person on the machine.
    provider: Literal["rules", "ollama", "anthropic", "gemini", "claude-agent-sdk"]
    gold_set: Literal["development", "holdout"] = "development"


class Run(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    state: BenchmarkState
    provider: str
    model: str
    versions: dict[str, Any]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    metrics: dict[str, Any] | None
    error_message: str | None


class Case(BaseModel):
    case_id: str
    family: str
    question: str
    rationale: str
    passed: bool
    expected_status: str
    status: str
    grades: dict[str, Any]
    answer: dict[str, Any] | None
    tool_calls: list[dict[str, Any]]
    model_id: str | None
    latency_ms: int
    estimated_api_cost: float | None


class RunDetail(Run):
    cases: list[Case]


@router.get("/runs")
def list_runs(access: Read) -> list[Run]:
    query = select(m.BenchmarkRun).order_by(m.BenchmarkRun.created_at.desc()).limit(50)
    return [Run.model_validate(r) for r in access.session.scalars(query)]


@router.post("/runs", status_code=202)
def start_run(request: Request, access: Start, body: RunRequest) -> Run:
    """Queue a run over all gold cases. With a paid model this costs money, so only one can wait at a time."""
    busy = select(m.BenchmarkRun.id).where(
        m.BenchmarkRun.state.in_((BenchmarkState.QUEUED, BenchmarkState.RUNNING))
    )
    if access.session.scalar(busy.limit(1)):
        raise ApiError(409, "ALREADY_RUNNING", "Another benchmark is waiting or running.")
    run = queue_run(
        access.session,
        access.caller.tenant_id,
        body.provider,
        request.app.state.embedder,
        gold_set=body.gold_set,
    )
    access.session.refresh(run)
    return Run.model_validate(run)


@router.get("/runs/{run_id}")
def get_run(access: Read, run_id: str) -> RunDetail:
    run = access.session.scalar(select(m.BenchmarkRun).where(m.BenchmarkRun.id == run_id))
    if run is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return RunDetail(**Run.model_validate(run).model_dump(), cases=_cases(access.session, run_id))


def _cases(session: Session, run_id: str) -> list[Case]:
    gold = {c.id: c for path in GOLD_SETS.values() for c in load_gold_set(path).cases}
    rows = session.scalars(
        select(m.BenchmarkResult)
        .where(m.BenchmarkResult.run_id == run_id)
        .order_by(m.BenchmarkResult.family, m.BenchmarkResult.case_id)
    )
    names = [n for n in Case.model_fields if n not in ("question", "rationale", "estimated_api_cost")]
    return [
        Case(
            **{n: getattr(r, n) for n in names},
            question=gold[r.case_id].question if r.case_id in gold else "",
            rationale=gold[r.case_id].rationale if r.case_id in gold else "",
            estimated_api_cost=cost(r.model_id, r.usage),
        )
        for r in rows
    ]
