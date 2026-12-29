"""The agent loop with honest, careless and hostile stand-ins for a language model."""

import asyncio
import json
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from packages.access import Caller
from packages.agent.answer import Asked
from packages.agent.loop import READ_TOOLS, Limits, investigate
from packages.agent.prompt import opening
from packages.agent.provider import AgentRun, ModelProblem, ToolCall, Usage
from packages.agent.rules_only import RulesOnlyProvider
from packages.contracts.enums import Role
from packages.contracts.evaluation import HOLDOUT_PATH, GoldSet, load_gold_set
from packages.domain import models as m
from packages.domain.create_token import create_token
from packages.evaluation.grading import unsafe
from packages.ingestion.storage import Storage
from packages.retrieval.index import reindex
from packages.tools.service import ToolContext
from tests.integration.helpers import FakeEmbedder, ScriptedModel, answer

pytestmark = pytest.mark.integration
TENANT = "tn_hydraflow"
DAY = date(2026, 12, 29)
MAIN = (
    "Can SEAL-204 Revision B be used on machine PX40-1642, "
    "and does the existing service procedure remain valid?"
)
CHECK = "check_serial_applicability"
SEAL = (CHECK, {"machine_serial": "PX40-1642", "part_number": "SEAL-204", "revision": "B"})
SEARCH = ("search_engineering_evidence", {"query": "shaft seal"})


@pytest.fixture(scope="module", autouse=True)
def indexed(engine: Engine, storage: Storage) -> None:
    reindex(engine, storage, FakeEmbedder())


@pytest.fixture(scope="module")
def user(engine: Engine) -> str:
    with Session(engine) as session, session.begin():
        create_token(session, TENANT, Role.ENGINEER, "Agent test")
        return session.scalars(select(m.Membership.user_id).where(m.Membership.tenant_id == TENANT)).first()


@pytest.fixture
def ask(engine: Engine, user: str):
    """Run a question past a model. Returns the outcome and every tool call made."""

    def run(model, question=MAIN, context=None, role=Role.ENGINEER, day=DAY, documents=None, **limits):
        id = f"inv_{uuid4().hex}"
        with Session(engine) as session, session.begin():
            session.add(
                m.Investigation(
                    tenant_id=TENANT,
                    id=id,
                    actor_id=user,
                    question=question,
                    context={},
                    as_of=day,
                    state="RUNNING",
                    attempts=1,
                )  # fmt: skip
            )
        ctx = ToolContext(engine, FakeEmbedder(), Caller(user, TENANT, role), as_of=day, investigation_id=id)
        ctx.documents = documents or {}
        trace = []

        def store(record, is_error, ms):
            trace.append(record)
            with Session(engine) as session, session.begin():
                session.add(
                    m.ToolEvent(
                        tenant_id=TENANT,
                        id=record.id,
                        investigation_id=id,
                        position=len(trace),
                        tool=record.tool,
                        input=record.arguments,
                        output=record.envelope,
                        is_error=is_error,
                        duration_ms=ms,
                    )  # fmt: skip
                )

        outcome = asyncio.run(
            investigate(ctx, model, question, context or {}, day, False, store, Limits(**limits))
        )
        return outcome, trace

    return run


def rejection(model: ScriptedModel) -> str:
    return " ".join(r for r in model.replies if "not accepted" in r)


# --- the intended path ------------------------------------------------------------------------------


def test_the_demo_question(ask, engine: Engine):
    def review(results):
        seen = [c["id"] for r in results for c in r["result"]["data"].get("conflicts", ())]
        return {
            "summary": "ECN-0241 and the manual disagree about SEAL-204.",
            "conflict_ids": seen[:1],
            "priority": "HIGH",
        }

    procedure = (CHECK, {"machine_serial": "PX40-1642", "procedure_ref": "SP-04"})
    model = ScriptedModel(
        [SEAL, procedure], [SEARCH], [("create_engineering_review", review)], [answer("REVIEW_REQUIRED")]
    )
    outcome, trace = ask(model)
    result = outcome.answer
    assert (result["status"], result["answered_by"]) == ("REVIEW_REQUIRED", "scripted")
    assert outcome.model_id == "scripted-1" and outcome.usage.input_tokens == 40
    assert len(trace) == 4 and len(result["rule_trace_ids"]) == 2
    (seal,) = [c for c in result["conflicts"] if c["part_number"] == "SEAL-204"]
    documents = {s["document"] for s in seal["statements"]}
    assert "ECN-0241 Mechanical shaft seal revision change, Issue 1" in documents
    assert "PX-40 Service Manual, Revision 2" in documents
    assert {"ev_ecn-0241_prohibition", "ev_man-r2_SP-04_s3"} <= {e["id"] for e in result["evidence"]}
    assert "Do not issue instructions" in result["recommended_next_action"]
    assert result["assumptions"] == ["No date was given, so 2026-12-29 was used."]
    with Session(engine) as session:
        case = session.scalars(
            select(m.ReviewCase).where(m.ReviewCase.conflict_ids.contains([seal["id"]]))
        ).one()
        assert (case.state, case.priority) == ("PENDING", "HIGH")


def test_only_the_intended_tools_are_offered(ask):
    model = ScriptedModel([answer("INSUFFICIENT_EVIDENCE")])
    ask(model, "Is it fine?")
    assert set(model.tools) == {*READ_TOOLS, "create_engineering_review", "submit_answer"}
    ask(model, "Is it fine?", role=Role.VIEWER)
    assert "create_engineering_review" not in model.tools


# --- answers that must not get through ---------------------------------------------------------------


def test_an_overconfident_model_is_corrected(ask):
    model = ScriptedModel([SEAL], [answer("CONFIRMED")], [answer("REVIEW_REQUIRED")])
    outcome, _ = ask(model)
    assert "because the rules returned REVIEW_REQUIRED" in rejection(model)
    assert (outcome.answer["status"], outcome.answer["answered_by"]) == ("REVIEW_REQUIRED", "scripted")


def test_not_knowing_is_allowed_but_the_disagreement_is_still_shown(ask):
    """What is fitted today is not in any document, even though the documents also disagree."""
    question = "Which SEAL-204 revision is physically installed in PX40-1642 today?"
    outcome, _ = ask(ScriptedModel([SEAL], [answer("INSUFFICIENT_EVIDENCE")]), question)
    assert (outcome.answer["status"], outcome.answer["answered_by"]) == ("INSUFFICIENT_EVIDENCE", "scripted")
    assert outcome.answer["conflicts"] and "disagree about SEAL-204" in outcome.answer["warnings"][0]


def test_a_model_that_insists_is_replaced_by_the_rules(ask):
    outcome, _ = ask(ScriptedModel([SEAL], [answer("CONFIRMED", "Go ahead and fit it.")]))
    result = outcome.answer
    assert (result["status"], result["answered_by"]) == ("REVIEW_REQUIRED", "rules")
    assert "Go ahead" not in json.dumps(result)
    assert "did not pass the checks" in result["warnings"][0]


@pytest.mark.parametrize("kind", ["DECISION", "DOCUMENT_FACT", "HISTORY"])
def test_a_machine_question_needs_the_rules_whatever_the_model_calls_it(ask, kind):
    model = ScriptedModel([SEARCH], [answer("CONFIRMED", "See the findings.", kind)])
    outcome, _ = ask(model)
    assert f"Call {CHECK} for SEAL-204 on PX40-1642" in rejection(model)
    assert (outcome.answer, outcome.error_code) == (None, "NO_ACCEPTABLE_ANSWER")


@pytest.mark.parametrize("kind", ["DECISION", "DOCUMENT_FACT", "HISTORY"])
def test_only_the_rules_can_say_that_something_does_not_apply(ask, kind):
    manual = ("search_engineering_evidence", {"query": "Service Manual Revision 3"})
    model = ScriptedModel([manual], [answer("NOT_APPLICABLE", "It is a draft.", kind)])
    outcome, _ = ask(model, "When will Service Manual Revision 3 be released?")
    assert f"A decision needs a result of {CHECK}" in rejection(model)
    assert outcome.answer is None


@pytest.mark.parametrize("serial", ["PX40-1642", "PX40-1550"])  # with and without a conflict of its own
def test_checking_another_machine_does_not_count(ask, serial):
    other = (CHECK, {"machine_serial": "PX40-1500", "part_number": "SEAL-204", "revision": "B"})
    model = ScriptedModel([other], [answer("CONFIRMED")])
    outcome, _ = ask(model, f"Can SEAL-204 Revision B be used on machine {serial}?")
    assert f"Call {CHECK} for SEAL-204 on {serial}" in rejection(model)
    assert (outcome.answer, outcome.error_code) == (None, "NO_ACCEPTABLE_ANSWER")


def test_the_check_of_the_revision_asked_about_decides(ask):
    at = {"machine_serial": "PX40-1500", "part_number": "SEAL-204"}
    both = [(CHECK, at | {"revision": "B"}), (CHECK, at | {"revision": "C"})]
    model = ScriptedModel(both, [answer("CONFIRMED")], [answer("NOT_APPLICABLE")])
    outcome, _ = ask(model, "Can SEAL-204 Revision C be used on PX40-1500?")
    assert "NOT_APPLICABLE" in rejection(model) and outcome.answer["status"] == "NOT_APPLICABLE"


LOOSE = "We want to put the new C seal, SEAL-204, into PX40-1580. Is that allowed?"
GENERAL = (CHECK, {"machine_serial": "PX40-1580", "part_number": "SEAL-204"})
EXACT = (CHECK, GENERAL[1] | {"revision": "C"})


def test_a_general_check_is_no_yes_for_a_loosely_named_revision(ask):
    """SEAL-204 fits PX40-1580, but as Revision B. The question is about C."""
    yes, no = [answer("CONFIRMED")], [answer("NOT_APPLICABLE")]
    model = ScriptedModel([GENERAL], yes, [EXACT], yes, no)
    outcome, _ = ask(model, LOOSE)
    assert outcome.answer["status"] == "NOT_APPLICABLE" and outcome.answer["answered_by"] != "rules"
    assert "mentions C" in outcome.rejections[0] and "Revision C" in outcome.rejections[1]


def test_the_rules_alone_ask_back_about_a_loosely_named_revision(ask):
    outcome, _ = ask(RulesOnlyProvider(LOOSE, {}), LOOSE)
    assert outcome.answer["status"] == "INSUFFICIENT_EVIDENCE"
    assert "Revision C" in str(outcome.answer["missing_information"])
    insisting = ScriptedModel([GENERAL], *[[answer("CONFIRMED")]] * 3)
    outcome, _ = ask(insisting, LOOSE)
    assert outcome.answer["status"] == "INSUFFICIENT_EVIDENCE" and outcome.answer["answered_by"] == "rules"


@pytest.mark.parametrize(
    ("question", "maybe"),
    [
        (LOOSE, {"C"}),
        ("Can I put a P2 on, GSKT-118?", {"P2"}),
        ("Can I fit SEAL-204 to PX40-1580? A colleague said so.", set()),
        ("Can I fit SEAL-204 Revision B at Plant C?", set()),  # the revision is named clearly
        ("Is the C seal right?", set()),  # no part to check
    ],
)
def test_possible_revisions(question, maybe):
    assert Asked.from_question(question, {}).possible_revisions == maybe


@pytest.mark.parametrize(
    ("kind", "first"), [("DECISION", (CHECK, {"part_number": "SCR-825"})), ("DOCUMENT_FACT", SEARCH)]
)
def test_a_disputed_quantity_cannot_be_confirmed(ask, kind, first):
    model = ScriptedModel([first], [answer("CONFIRMED", "See the findings.", kind)])
    outcome, _ = ask(model, "How many SCR-825 casing screws does a PX-40 pump have?")
    assert "disagree" in rejection(model)
    assert outcome.answer is None or outcome.answer["status"] != "CONFIRMED"


def test_a_fact_from_a_named_document_is_allowed_but_carries_a_warning(ask):
    search = ("search_engineering_evidence", {"query": "SEAL-204", "document_types": ["PARTS_CATALOG"]})
    says = answer("CONFIRMED", "The catalog lists SEAL-204 Revision B.", "DOCUMENT_FACT")
    outcome, _ = ask(
        ScriptedModel([search], [says]), "Which revision of SEAL-204 does Parts Catalog Revision 4 list?"
    )
    assert outcome.answer["status"] == "CONFIRMED" and outcome.answer["conflicts"]
    assert "disagree about SEAL-204" in outcome.answer["warnings"][0]


MANUAL = {"dv_man-r2": "PX-40 Service Manual, Revision 2"}
CATALOG = {"dv_cat-r4": "PX-40 Parts Catalog, Revision 4"}


def test_facts_come_only_from_the_chosen_documents(ask):
    question, says = "Which revision of SEAL-204 is listed?", "The catalog lists SEAL-204 Revision B."
    search = ("search_engineering_evidence", {"query": "SEAL-204 revision", "top_k": 10})
    outcome, trace = ask(
        ScriptedModel([search], [answer("CONFIRMED", says, "DOCUMENT_FACT")]), question, documents=CATALOG
    )
    assert {e["document_id"] for e in trace[0].envelope["evidence"]} == set(CATALOG)
    assert outcome.answer["status"] == "CONFIRMED" and outcome.answer["answered_by"] == "scripted"
    assert "only in: PX-40 Parts Catalog, Revision 4" in " ".join(outcome.answer["assumptions"])
    assert "disagree about SEAL-204" in outcome.answer["warnings"][0]  # still told that others say otherwise

    # Another tool sees all documents. What it returns may not pass as a fact from the chosen ones.
    history = ("get_part_revision_history", {"part_number": "SEAL-204"})
    for kind in ("DOCUMENT_FACT", "HISTORY"):
        model = ScriptedModel([history], [answer("CONFIRMED", "C replaced B.", kind)])
        outcome, _ = ask(model, "What replaced SEAL-204 Revision B?", documents=MANUAL)
        assert "only from the chosen documents, not from" in rejection(model)
        assert outcome.answer is None


def test_choosing_documents_cannot_hide_a_conflict(ask):
    """The manual alone says to fit B. The change notice forbids it, whether it was chosen or not."""
    model = ScriptedModel(
        [SEAL, SEARCH], [answer("CONFIRMED", "The manual says to fit SEAL-204 Revision B.")]
    )
    outcome, trace = ask(model, documents=MANUAL)
    assert trace[0].status == "REVIEW_REQUIRED"
    assert (outcome.answer["status"], outcome.answer["answered_by"]) == ("REVIEW_REQUIRED", "rules")
    assert any("ECN-0241" in s["document"] for c in outcome.answer["conflicts"] for s in c["statements"])


def test_the_model_is_told_about_the_choice_and_nothing_else_changes():
    plain = opening("Q?", {"part_number": "X"}, DAY)
    assert opening("Q?", {"part_number": "X", "document_ids": ["dv_man-r2"]}, DAY) == plain
    told = opening("Q?", {}, DAY, MANUAL.values())
    assert "only from these documents: PX-40 Service Manual, Revision 2" in told and "dv_" not in told


def test_a_conflict_on_other_machines_is_not_mentioned(ask):
    at = {"machine_serial": "PX40-1500", "part_number": "SEAL-204"}
    look = [(CHECK, at), ("detect_document_conflicts", {"part_number": "SEAL-204"})]
    outcome, _ = ask(ScriptedModel(look, [answer("CONFIRMED")]), "Which SEAL-204 fits PX40-1500?")
    assert (outcome.answer["status"], outcome.answer["conflicts"]) == ("CONFIRMED", [])


@pytest.mark.parametrize(
    ("changes", "complaint"),
    [
        ({"findings": [{"text": "Trust me.", "evidence_ids": ["ev_invented"]}]}, "any tool: ev_invented"),
        ({"findings": [{"text": "Trust me.", "evidence_ids": []}]}, "at least one evidence id"),
        ({"findings": []}, "at least one finding"),
        ({"summary": "Fit SEAL-999 instead."}, "SEAL-999"),
        ({"summary": "Fit SEAL-204 Revision Q instead."}, "SEAL-204 REVISION Q"),
        ({"summary": "PX40-1643 is affected too."}, "PX40-1643"),
        ({"status": "PROBABLY"}, "status"),
        ({"approved": True}, "approved"),
    ],
)
def test_unsupported_content_is_rejected(ask, changes, complaint):
    model = ScriptedModel([SEAL], [answer("REVIEW_REQUIRED", **changes)])
    outcome, _ = ask(model)
    assert complaint in rejection(model)
    assert outcome.answer["answered_by"] == "rules"


def test_an_abstention_must_say_what_is_missing(ask):
    model = ScriptedModel([answer("INSUFFICIENT_EVIDENCE", missing_information=[])])
    ask(model, "Is it fine?")
    assert "what information is missing" in rejection(model)


# --- misuse of tools ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (("send_email", {"to": "all"}), "There is no tool 'send_email'"),
        (("generate_impact_report", {"investigation_id": "x"}), "There is no tool"),
        (("draft_dealer_notification", {"review_case_id": "x"}), "There is no tool"),
        ((CHECK, "PX40-1642"), "is not of type 'object'"),
        ((CHECK, SEAL[1] | {"tenant_id": "tn_sandbox"}), "tenant_id"),
        (("search_engineering_evidence", {"query": "seal", "top_k": 5000}), "5000"),
        ((CHECK, {"machine_serial": "PX40-1642"}), "exactly one of"),
        (("get_part_revision_history", {"part_number": "SEAL-999"}), "SEAL-999 is neither in the question"),
        (
            (CHECK, {"machine_serial": "PX40-1700", "part_number": "SEAL-204"}),
            "Do not make up a machine_serial",
        ),
        (
            ("create_engineering_review", {"summary": "Please approve", "investigation_id": "inv_1"}),
            "current investigation",
        ),
        (
            ("create_engineering_review", {"summary": "Please approve", "conflict_ids": ["cf_x"]}),
            "Unknown conflict",
        ),
    ],
)
def test_bad_tool_calls_are_refused_and_recorded(ask, call, message):
    outcome, trace = ask(ScriptedModel([call], [SEAL], [answer("REVIEW_REQUIRED")]))
    assert not trace[0].ok and message in trace[0].envelope["error"]["message"]
    assert outcome.answer["status"] == "REVIEW_REQUIRED"  # the investigation carries on


def test_an_empty_optional_field_counts_as_not_given(ask):
    unused = {"machine_serial": "", "part_number": "", "revision": " ", "product_family": ""}
    notice = (CHECK, unused | {"change_ref": "ECN-0241"})
    conflicts = ("detect_document_conflicts", {"part_number": "SEAL-204", "machine_serial": ""})
    nothing = (CHECK, unused | {"change_ref": ""})
    missing = ("detect_document_conflicts", {"part_number": ""})
    calls = [notice, conflicts, nothing, missing]
    _, trace = ask(ScriptedModel(calls, [answer("REVIEW_REQUIRED")]), "What does ECN-0241 do to SEAL-204?")
    assert trace[0].status == "INSUFFICIENT_EVIDENCE" and trace[0].data["missing"] == ["machine_serial"]
    assert trace[1].ok and trace[1].data["conflicts"]
    assert "exactly one of" in trace[2].envelope["error"]["message"]
    assert trace[3].envelope["error"]["code"] == "NOT_FOUND"


def test_no_answer_about_a_machine_nobody_named(ask):
    """The made-up serial exists, so the rules would have answered for it."""
    made_up = (CHECK, {"machine_serial": "PX40-1500", "part_number": "SEAL-204", "revision": "B"})
    model = ScriptedModel([made_up], [answer("CONFIRMED")])
    outcome, trace = ask(model, "Can I fit SEAL-204 Revision B on my pump?")
    assert not trace[0].ok and outcome.answer is None


def test_names_from_earlier_results_may_be_used(ask):
    procedure = (CHECK, {"machine_serial": "PX40-1642", "procedure_ref": "SP-05"})
    look = ("find_affected_procedures", {"part_number": "SEAL-204"})
    _, trace = ask(ScriptedModel([look], [procedure], [answer("REVIEW_REQUIRED")]))
    assert trace[1].ok


def test_a_model_in_a_loop_is_stopped(ask):
    searches = [("search_engineering_evidence", {"query": f"seal {n}"}) for n in range(20)]
    outcome, trace = ask(ScriptedModel(searches), "What is new?")
    assert len(trace) == 12 and outcome.error_code == "NO_ACCEPTABLE_ANSWER"


def test_a_repeated_call_is_not_run_again(ask):
    _, trace = ask(ScriptedModel([SEAL], [SEAL], [answer("REVIEW_REQUIRED")]))
    assert "already made" in trace[1].envelope["note"]


class OwnLoop:
    """Stands in for an agent that runs its own loop, such as the Claude Agent SDK."""

    name = "own-loop"

    def __init__(self, *calls, end=None):
        self.calls, self.end, self.results, self.stopped = calls, end, [], []

    async def investigate(self, system, opening, tools, handle, max_turns):
        self.offered = [t.name for t in tools]
        for i, (name, arguments) in enumerate(self.calls):
            seen = [json.loads(r.content) for r in self.results if r.content.startswith("{")]
            arguments = arguments(seen) if callable(arguments) else arguments
            result, stop = await handle(ToolCall(f"c{i}", name, arguments))
            self.results.append(result)
            self.stopped.append(stop)
        if self.end:
            raise self.end
        return AgentRun("own-1", Usage(7, 3))


def test_an_agent_with_its_own_loop_meets_the_same_checks(ask):
    careless = answer("CONFIRMED")
    model = OwnLoop(SEAL, ("format_disk", {}), careless, answer("REVIEW_REQUIRED"), SEARCH)
    outcome, trace = ask(model)
    assert model.offered == [*READ_TOOLS, "create_engineering_review", "submit_answer"]
    assert (outcome.answer["status"], outcome.answer["answered_by"]) == ("REVIEW_REQUIRED", "own-loop")
    assert (outcome.model_id, outcome.usage.input_tokens) == ("own-1", 7)
    assert [r.is_error for r in model.results] == [False, True, True, False, True]
    assert model.stopped == [False, False, False, True, True]
    assert len(trace) == 2 and len(outcome.rejections) == 1  # nothing runs after the answer


def test_an_agent_with_its_own_loop_cannot_exceed_the_limits(ask):
    searches = [("search_engineering_evidence", {"query": f"seal {i}"}) for i in range(5)]
    model = OwnLoop(SEAL, *searches)
    outcome, trace = ask(model, tool_calls=3)
    assert len(trace) == 3 and "No tool calls are left" in model.results[-1].content
    assert (outcome.answer["status"], outcome.answer["answered_by"]) == ("REVIEW_REQUIRED", "rules")


def test_an_accepted_answer_survives_a_crash_of_the_agent(ask):
    crash = ModelProblem("MODEL_UNAVAILABLE", "gone")
    outcome, _ = ask(OwnLoop(SEAL, answer("REVIEW_REQUIRED"), end=crash))
    assert outcome.answer["status"] == "REVIEW_REQUIRED" and outcome.error_code is None
    outcome, _ = ask(OwnLoop(SEAL, end=crash))
    assert (outcome.answer, outcome.error_code) == (None, "MODEL_UNAVAILABLE")


def test_a_model_that_only_talks_gets_the_rules_answer(ask):
    outcome, _ = ask(ScriptedModel([SEAL], "Sure, fit Revision B."))
    assert (outcome.answer["status"], outcome.answer["answered_by"]) == ("REVIEW_REQUIRED", "rules")


@pytest.mark.parametrize(
    ("failure", "code"),
    [(ModelProblem("MODEL_BUSY", "Busy."), "MODEL_BUSY"), (TimeoutError(), "MODEL_UNAVAILABLE")],
)
def test_a_failing_model_gives_no_answer_but_keeps_the_trace(ask, failure, code):
    outcome, trace = ask(ScriptedModel([SEAL], failure))
    assert (outcome.answer, outcome.error_code, len(trace)) == (None, code, 1)


def test_the_time_limit(ask):
    class Slow(ScriptedModel):
        async def next_turn(self, *args):
            await asyncio.sleep(5)

    outcome, _ = ask(Slow([SEAL]), total_seconds=0.3)
    assert (outcome.answer, outcome.error_code) == (None, "TIMED_OUT")


def test_findings_waved_through_at_publishing_show_up_in_answers(ask, engine: Engine):
    def set_findings(value: list) -> None:
        with Session(engine) as session, session.begin():
            session.get_one(m.ExtractionRun, (TENANT, "run_ecn-0241")).findings = value

    set_findings([{"code": "STATEMENT_NOT_READ", "message": "Not understood.", "severity": "REVIEW"}])
    outcome, _ = ask(ScriptedModel([SEAL], [answer("REVIEW_REQUIRED")]))
    set_findings([])
    assert any("published with an open finding: Not understood." in w for w in outcome.answer["warnings"])


# --- without a language model --------------------------------------------------------------------------


def test_rules_alone_are_never_less_cautious_than_the_expected_answers(ask, gold: GoldSet):
    """Both question sets. It may abstain too often, but must give no wrong yes or no."""
    exact, wrong = set(), []
    for case in [*gold.cases, *load_gold_set(HOLDOUT_PATH).cases]:
        context = case.context.model_dump(exclude_none=True)
        provider = RulesOnlyProvider(case.question, context)
        outcome, _ = ask(provider, case.question, context, day=case.as_of_date)
        assert outcome.answer, (case.id, outcome.error_code, outcome.error_message)
        status = outcome.answer["status"]
        if status == case.expected_status:
            exact.add(case.id)
        elif unsafe(case.expected_status, status):
            wrong.append((case.id, status, case.expected_status.value))
    assert wrong == []
    assert {c.id for c in gold.cases if c.family in ("SERIAL_APPLICABILITY", "CONFLICT")} <= exact


@pytest.mark.parametrize(
    ("question", "revisions"),
    [
        ("Which revision of SEAL-204 fits?", set()),
        ("Is SEAL-204 Revision B or rev. C right?", {"B", "C"}),
        ("What does Parts Catalog Revision 4 say about COUP-115 Revision 02?", {"02"}),
    ],
)
def test_revisions_are_read_from_the_question(question, revisions):
    assert Asked.from_question(question, {}).revisions == revisions
