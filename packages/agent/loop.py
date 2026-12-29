"""Run one investigation: let the model gather facts through MCP, then check its answer."""

import asyncio
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator
from mcp import Client
from pydantic import ValidationError

from packages.agent.answer import (
    Asked,
    SubmittedAnswer,
    ToolRecord,
    answer_from_rules,
    complete,
    problems,
)
from packages.agent.prompt import SYSTEM, opening
from packages.agent.provider import (
    AgentProvider,
    ModelProblem,
    ModelProvider,
    ModelTurn,
    ToolCall,
    ToolResult,
    ToolSpec,
    ToolTurn,
    Turn,
    Usage,
    UserTurn,
)
from packages.mcp_server.server import create_server
from packages.tools.service import ToolContext, ToolProblem, detect_document_conflicts

SUBMIT = "submit_answer"
READ_TOOLS = (
    "search_engineering_evidence",
    "get_part_revision_history",
    "check_serial_applicability",
    "find_affected_procedures",
    "detect_document_conflicts",
)
REVIEW_TOOL = "create_engineering_review"


@dataclass(frozen=True)
class Limits:
    turns: int = 8
    tool_calls: int = 12
    corrections: int = 2
    model_seconds: float = 120
    tool_seconds: float = 30
    total_seconds: float = 300


@dataclass
class Outcome:
    answer: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    model_id: str | None = None
    usage: Usage = field(default_factory=Usage)
    rejections: list[str] = field(default_factory=list)  # why the checks sent answers back


Event = Callable[[ToolRecord, bool, int], None]  # record, is error, milliseconds


async def investigate(
    ctx: ToolContext,
    provider: ModelProvider | AgentProvider,
    question: str,
    context: dict[str, Any],
    as_of: date,
    date_was_given: bool,
    on_event: Event,
    limits: Limits = Limits(),  # noqa: B008 - immutable
) -> Outcome:
    run = _Run(ctx, provider, question, context, as_of, date_was_given, on_event, limits)
    try:
        async with asyncio.timeout(limits.total_seconds):
            await run.go()
    except TimeoutError:
        run.stop("TIMED_OUT", "The investigation took too long.")
    except ModelProblem as problem:
        run.stop(problem.code, str(problem))
    return run.outcome


class _Run:
    def __init__(self, ctx, provider, question, context, as_of, date_was_given, on_event, limits) -> None:
        self.ctx, self.provider, self.question = ctx, provider, question
        self.context, self.as_of, self.date_was_given = context, as_of, date_was_given
        self.on_event, self.limits = on_event, limits
        asked = Asked.from_question(question, context)
        # Choosing documents names the source, as "what does the manual say" does.
        self.asked = replace(asked, names_a_source=asked.names_a_source or bool(ctx.documents))
        self.records: list[ToolRecord] = []
        self.outcome = Outcome()
        self.calls_made, self.corrections, self.accepted = 0, 0, False

    def stop(self, code: str, message: str) -> None:
        self.outcome.answer = None
        self.outcome.error_code, self.outcome.error_message = code, message

    async def go(self) -> None:
        failure: Exception | None = None
        allowed = [*READ_TOOLS] + ([REVIEW_TOOL] if self.ctx.caller.may("reviews:create") else [])
        async with Client(create_server(lambda: self.ctx, only=allowed)) as client:
            listed = (await client.list_tools()).tools
            tools = [ToolSpec(t.name, t.description or "", _closed(t.input_schema)) for t in listed]
            schema = _closed(SubmittedAnswer.model_json_schema())
            submit = ToolSpec(SUBMIT, "Finish the investigation with this answer.", schema)
            # The client wraps errors raised in this block, so carry them out and raise them afterwards.
            try:
                if hasattr(self.provider, "investigate"):
                    await self._delegate(client, [*tools, submit])
                else:
                    await self._converse(client, [*tools, submit])
                if not self.accepted:
                    await self._fall_back()
            except Exception as error:
                failure = error
        if failure:
            raise failure

    async def _converse(self, client: Client, tools: list[ToolSpec]) -> None:
        schemas = {t.name: Draft202012Validator(t.schema) for t in tools}
        turns: list[Turn] = [UserTurn(self._opening())]
        for _ in range(self.limits.turns):
            reply = await self._ask_model(turns, tools)
            turns.append(reply)
            if not reply.calls:
                turns.append(UserTurn(f"Finish by calling {SUBMIT}."))
                continue
            results = []
            for call in reply.calls:
                results.append(await self._handle(client, call, schemas))
                if self.accepted:
                    return
            turns.append(ToolTurn(tuple(results)))
            if self._finished():
                return

    async def _delegate(self, client: Client, tools: list[ToolSpec]) -> None:
        """The provider runs the loop, but can do nothing except through `handle`."""
        schemas = {t.name: Draft202012Validator(t.schema) for t in tools}

        async def handle(call: ToolCall) -> tuple[ToolResult, bool]:
            if self._finished():
                return ToolResult(call.id, call.name, "The investigation is finished.", True), True
            result = await self._handle(client, call, schemas)
            return result, self._finished()

        try:
            run = await self.provider.investigate(SYSTEM, self._opening(), tools, handle, self.limits.turns)
        except ModelProblem:
            if not self.accepted:  # an answer that passed the checks stays valid
                raise
        else:
            self.outcome.model_id, self.outcome.usage = run.model_id, run.usage

    def _opening(self) -> str:
        return opening(self.question, self.context, self.as_of, self.ctx.documents.values())

    def _finished(self) -> bool:
        return self.accepted or self.corrections > self.limits.corrections

    async def _handle(self, client: Client, call: ToolCall, schemas: dict[str, Any]) -> ToolResult:
        if call.name == SUBMIT:
            rejected = await self._judge(call)
            if rejected is None:
                self.accepted = True
                return ToolResult(call.id, call.name, "The answer was accepted.", False)
            self.corrections += 1
            self.outcome.rejections.append(rejected[:500])
            return ToolResult(call.id, call.name, rejected, True)
        if self.calls_made >= self.limits.tool_calls:
            message = f"No tool calls are left. Call {SUBMIT} with what you have."
            return ToolResult(call.id, call.name, message, True)
        self.calls_made += 1
        return await self._use_tool(client, call, schemas)

    async def _ask_model(self, turns: list[Turn], tools: list[ToolSpec]) -> ModelTurn:
        try:
            async with asyncio.timeout(self.limits.model_seconds):
                reply = await self.provider.next_turn(SYSTEM, tuple(turns), tools)
        except TimeoutError as error:
            raise ModelProblem("MODEL_UNAVAILABLE", "The language model did not answer in time.") from error
        self.outcome.model_id = reply.model_id
        self.outcome.usage += reply.usage
        return reply

    async def _use_tool(self, client: Client, call: ToolCall, schemas: dict[str, Any]) -> ToolResult:
        started = time.monotonic()
        arguments = call.arguments if isinstance(call.arguments, dict) else {}
        envelope = (
            self._refusal(call, schemas) or self._invented(arguments) or self._repeat(call.name, arguments)
        )
        if envelope is None:
            try:
                result = await client.call_tool(
                    call.name, arguments, read_timeout_seconds=self.limits.tool_seconds
                )
                envelope = result.structured_content or _error(
                    "INVALID_ARGUMENT", " ".join(getattr(c, "text", "") for c in result.content)[:500]
                )
            except Exception as error:  # the tool server is gone or too slow
                envelope = _error("TEMPORARY_FAILURE", f"The tool did not answer ({type(error).__name__}).")
        record = ToolRecord(f"te_{uuid4().hex}", call.name[:100], arguments, envelope)
        self.records.append(record)
        self.on_event(record, not record.ok, int((time.monotonic() - started) * 1000))
        return ToolResult(call.id, call.name, json.dumps(envelope, ensure_ascii=False), not record.ok)

    @staticmethod
    def _refusal(call: ToolCall, schemas: dict[str, Any]) -> dict[str, Any] | None:
        """Refuse unknown tools and malformed arguments before anything runs."""
        if call.name not in schemas:
            return _error("INVALID_ARGUMENT", f"There is no tool {call.name[:100]!r}.")
        found = sorted(schemas[call.name].iter_errors(call.arguments), key=lambda e: str(e.path))
        if not found:
            return None
        return _error("INVALID_ARGUMENT", "; ".join(e.message[:200] for e in found[:3]))

    def _invented(self, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """Refuse names that occur neither in the question nor in any result so far.

        A made-up but valid serial would otherwise get a correct answer about a machine nobody asked about.
        """
        seen = [str(self.context), *self.ctx.documents.values(), *(str(r.envelope) for r in self.records)]
        known = " ".join([self.question, *seen]).upper()
        for key in ("machine_serial", "part_number", "change_ref", "procedure_ref"):
            name = arguments.get(key)
            if name and not re.search(rf"(?<![\w-]){re.escape(name.upper())}(?![\w-])", known):
                message = (
                    f"{name} is neither in the question nor in any result. Do not make up a {key}. "
                    "Leave it out, or copy it exactly."
                )
                return _error("INVALID_ARGUMENT", message)
        return None

    def _repeat(self, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        for r in self.records:
            if (r.tool, r.arguments) == (name, arguments) and r.ok:
                return r.envelope | {"note": "You already made this call. This is the same result."}
        return None

    async def _judge(self, call: ToolCall) -> str | None:
        """Accept the answer, or return what is wrong with it."""
        try:
            answer = SubmittedAnswer.model_validate(call.arguments)
        except ValidationError as error:
            listed = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
            return f"The answer was not accepted. {listed}"
        conflicts, _ = await asyncio.to_thread(self._conflicts)
        wrong = problems(answer, self.asked, self.records, self.question, bool(conflicts), self.ctx.documents)
        if wrong:
            return "The answer was not accepted. " + " ".join(wrong)
        await self._accept(answer, self.provider.name)
        return None

    async def _fall_back(self) -> None:
        conflicts, _ = await asyncio.to_thread(self._conflicts)
        answer = answer_from_rules(self.asked, self.records, conflicts)
        if answer is None:
            self.stop("NO_ACCEPTABLE_ANSWER", "The documents do not support an answer. Try rephrasing.")
        else:
            await self._accept(answer, "rules")

    async def _accept(self, answer: SubmittedAnswer, answered_by: str) -> None:
        conflicts, from_check = await asyncio.to_thread(self._conflicts)
        assumptions = [] if self.date_was_given else [f"No date was given, so {self.as_of} was used."]
        if self.ctx.documents:
            chosen = "; ".join(self.ctx.documents.values())
            assumptions.append(
                f"Facts were looked up only in: {chosen}. Decisions and disagreements use all published "
                "documents."
            )
        warnings = [w for r in self.records for w in r.envelope.get("warnings", ())]
        if answered_by == "rules" and self.provider.name != "rules":
            warnings.insert(0, "The model's own answer did not pass the checks. This is the rules' result.")
        self.outcome.answer = complete(
            answer, [*self.records, *from_check], conflicts, assumptions, warnings, answered_by
        )

    def _conflicts(self) -> tuple[list[dict[str, Any]], list[ToolRecord]]:
        """Every conflict seen, plus those about the parts in the question even if the model never looked."""
        extra = []
        serial = next(iter(sorted(self.asked.serials)), None)
        for name in sorted(self.asked.subjects):
            try:
                envelope = detect_document_conflicts(self.ctx, name, serial, as_of_date=self._date_used())
            except ToolProblem:
                continue  # not a known part, or not a valid serial
            extra.append(ToolRecord("", "", {}, envelope))
        # A conflict that concerns other machines than the one asked about would only confuse the answer.
        relevant = [
            r for r in self.records
            if not self.asked.serials
            or (r.arguments.get("machine_serial") or "").upper() in self.asked.serials
        ]  # fmt: skip
        found = {c["id"]: c for r in [*relevant, *extra] if r.ok for c in r.data.get("conflicts", ())}
        return list(found.values()), extra

    def _date_used(self) -> date:
        """The date the model read from the question, if its checks agree on one."""
        dates = {r.envelope["trace"].get("as_of_date") for r in self.records if r.ok} - {None}
        return date.fromisoformat(dates.pop()) if len(dates) == 1 else self.as_of


def _error(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _closed(schema: dict[str, Any]) -> dict[str, Any]:
    """Refuse arguments the tool does not know, instead of ignoring them."""
    return schema | {"additionalProperties": False}
