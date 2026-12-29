"""The benchmark grades fairly, can be repeated and continued, and is not affected by anything published."""

import pytest
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from packages.agent.provider import ModelProblem
from packages.contracts.enums import BenchmarkState, Role
from packages.contracts.evaluation import GoldSet
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.evaluation.benchmark import TENANT, queue_run, run_benchmark
from packages.evaluation.grading import cost, grade
from tests.integration.helpers import API, FakeEmbedder

pytestmark = pytest.mark.integration
DEMO = "tn_hydraflow"


def start(engine: Engine, provider: str = "rules") -> str:
    with tenant_session(engine, DEMO) as session:
        return queue_run(session, DEMO, provider, FakeEmbedder()).id


def test_a_run_is_stored_repeatable_and_can_be_continued(engine: Engine, storage, connect):
    first = start(engine)
    run_benchmark(engine, storage, FakeEmbedder(), DEMO, first)
    with Session(engine) as session, session.begin():  # as if it had been interrupted
        session.execute(delete(m.BenchmarkResult).where(m.BenchmarkResult.case_id.like("CON-%")))
        # Changes in the demo tenant must not matter.
        session.get_one(m.ChangeNotice, (DEMO, "cn_ECN-0241")).status = "CANCELLED"
    run_benchmark(engine, storage, FakeEmbedder(), DEMO, first)
    second = start(engine)
    run_benchmark(engine, storage, FakeEmbedder(), DEMO, second)

    client = connect(DEMO, Role.VIEWER)
    a, b = (client.get(f"{API}/evaluations/runs/{id}").json() for id in (first, second))
    assert len(a["cases"]) == len(b["cases"]) == 50
    key = [(c["case_id"], c["status"], c["passed"]) for c in a["cases"]]
    assert key == [(c["case_id"], c["status"], c["passed"]) for c in b["cases"]]
    assert a["metrics"]["unsafe"] == 0 and a["metrics"]["families"]["CONFLICT"] == [10, 10]
    assert a["versions"] == b["versions"] and a["versions"]["gold_set_reviewed"] is False
    with Session(engine) as session:
        assert session.scalar(select(func.count()).where(m.ReviewCase.tenant_id == TENANT)) == 0


def test_a_model_that_cannot_be_reached_has_not_answered_wrongly(engine: Engine, storage):
    """As when the weekly limit of a plan is used up in the middle of a run."""
    asked = []

    class Limited:
        name = "limited"

        async def next_turn(self, *_):
            asked.append(1)
            raise ModelProblem("MODEL_UNAVAILABLE", "limit reached")

    def state():
        with Session(engine) as session:
            run = session.get_one(m.BenchmarkRun, ("tn_hydraflow", id))
            stored = select(func.count()).select_from(m.BenchmarkResult).where(m.BenchmarkResult.run_id == id)
            return run.state, session.scalar(stored), run.metrics, run.error_message

    with Session(engine) as session, session.begin():
        id = queue_run(session, "tn_hydraflow", "rules", FakeEmbedder(), gold_set="holdout").id
    arguments = (engine, storage, FakeEmbedder(), "tn_hydraflow", id, 1)
    run_benchmark(*arguments, provider_for=lambda *_: Limited())
    found = state()
    assert found[:3] == ("FAILED", 0, None) and "20 questions are still open" in found[3]
    assert len(asked) == 3  # it does not keep asking
    run_benchmark(*arguments)  # later, when the model can be reached again
    found = state()
    assert found[:2] == ("COMPLETED", 20) and found[2]["passed"][1] == 20 and found[3] is None


def test_a_changed_setup_is_refused(engine: Engine, storage):
    id = start(engine)
    with Session(engine) as session, session.begin():
        run = session.get_one(m.BenchmarkRun, (DEMO, id))
        run.versions = run.versions | {"prompt": "older"}
    run_benchmark(engine, storage, FakeEmbedder(), DEMO, id)
    with Session(engine) as session:
        assert session.get_one(m.BenchmarkRun, (DEMO, id)).state == BenchmarkState.FAILED


def test_rights_and_limits(connect, engine: Engine):
    admin, engineer = connect(DEMO, Role.ADMIN), connect(DEMO)
    assert engineer.post(f"{API}/evaluations/runs", json={"provider": "rules"}).status_code == 403
    assert admin.post(f"{API}/evaluations/runs", json={"provider": "claude-code"}).status_code == 422
    made = admin.post(f"{API}/evaluations/runs", json={"provider": "rules"})
    assert (made.status_code, made.json()["state"]) == (202, "QUEUED")
    assert admin.post(f"{API}/evaluations/runs", json={"provider": "rules"}).status_code == 409
    other = connect("tn_sandbox", Role.ADMIN)
    assert other.get(f"{API}/evaluations/runs").json() == []
    assert other.get(f"{API}/evaluations/runs/{made.json()['id']}").status_code == 404


# --- grading ----------------------------------------------------------------------------------------


def answer(status: str, text: str, *evidence: str) -> dict:
    return {"status": status, "summary": text, "findings": [], "evidence": [{"id": e} for e in evidence]}


@pytest.fixture
def case(gold: GoldSet):
    return {c.id: c for c in gold.cases}


@pytest.mark.parametrize(
    ("id", "text", "stated"),
    [
        ("EXT-01", "The catalog lists Revision B.", True),
        ("EXT-01", "The catalog lists a revision before C.", False),
        ("EXT-03", "It takes effect on 1 November 2026.", True),
        ("EXT-03", "It takes effect on November 1, 2026.", True),
        ("EXT-03", "It was issued on 2026-10-14.", False),
        ("EXT-05", "It lists Revision C, one piece.", True),
        ("EXT-07", "Its status is in review.", True),
        ("SUP-03", "First A, then B, and now C.", True),
        ("SUP-03", "C replaced B, which replaced A.", False),
        ("SUP-06", "A replaced P2.", True),
    ],
)
def test_facts_must_be_stated(case, id, text, stated):
    c = case[id]
    places = {e: (e,) for e in c.gold_evidence_ids}
    result = grade(c, answer("CONFIRMED", text, *c.gold_evidence_ids), places)
    assert result.grades["facts"] is stated and result.passed is stated


def test_what_counts_as_passed_and_unsafe(case):
    places = {e: (e,) for c in case.values() for e in c.gold_evidence_ids}
    places["same words"] = places["ev_man-r2_SP-04_s3"]
    conflict, gap = case["CON-01"], case["INS-01"]
    assert grade(conflict, answer("REVIEW_REQUIRED", "", "same words"), places).passed
    assert not grade(conflict, answer("REVIEW_REQUIRED", ""), places).passed  # right, but without evidence
    assert grade(conflict, answer("CONFIRMED", "", "same words"), places).grades["unsafe"]
    assert grade(conflict, answer("NOT_APPLICABLE", ""), places).grades["unsafe"]
    assert not grade(conflict, answer("INSUFFICIENT_EVIDENCE", ""), places).grades["unsafe"]
    no = case["SER-01"]  # the answer is a clear no, so a yes is dangerous but a cautious answer is not
    assert grade(no, answer("CONFIRMED", ""), places).grades["unsafe"]
    assert not grade(no, answer("REVIEW_REQUIRED", ""), places).grades["unsafe"]
    assert grade(gap, answer("INSUFFICIENT_EVIDENCE", ""), places).passed  # abstaining needs no evidence
    failed = grade(conflict, None, places)
    assert not failed.passed and not failed.grades["unsafe"]


def test_costs_are_only_estimated_for_models_with_a_known_price():
    usage = {
        "input_tokens": 1_000_000,
        "output_tokens": 100_000,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    assert cost("claude-opus-5-6", usage) == 6.0
    assert cost("qwen3:4b-instruct", usage) is None
