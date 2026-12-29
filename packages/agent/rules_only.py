"""Investigate without a language model.

It recognises part numbers, serials, notices and procedures in the question and asks the rules about them.
It cannot interpret anything else, and says so. Useful without a key, and as a baseline for comparing models.
"""

import json
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from packages.agent.answer import Asked, ToolRecord, answer_from_rules
from packages.agent.provider import ModelTurn, ToolCall, ToolSpec, ToolTurn, Turn

MODEL_ID = "rules-only"


class RulesOnlyProvider:
    name = "rules"

    def __init__(self, question: str, context: dict[str, Any]) -> None:
        self.question, self.context = question, context
        self.asked = Asked.from_question(question, context)

    async def next_turn(self, system: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]) -> ModelTurn:
        records = _records(turns)
        if not records:
            return _turn(self._questions())
        return _turn([("submit_answer", self._answer(records))])

    def _questions(self) -> list[tuple[str, dict[str, Any]]]:
        # A selected serial is passed on as it was given: it must never be corrected on the way.
        serial = self.context.get("machine_serial") or next(iter(sorted(self.asked.serials)), None)
        revision = self.context.get("revision") or (
            next(iter(self.asked.revisions)) if len(self.asked.revisions) == 1 else None
        )
        base = {"machine_serial": serial} if serial else {}
        calls: list[tuple[str, dict[str, Any]]] = []
        for name in sorted(self.asked.subjects):
            if name.startswith("ECN-"):
                calls.append(("check_serial_applicability", base | {"change_ref": name}))
            elif name.startswith("SP-"):
                calls.append(("check_serial_applicability", base | {"procedure_ref": name}))
            else:
                arguments = base | {"part_number": name} | ({"revision": revision} if revision else {})
                calls.append(("check_serial_applicability", arguments))
                calls.append(("find_affected_procedures", {"part_number": name}))
                calls.append(("detect_document_conflicts", base | {"part_number": name}))
        return calls or [("search_engineering_evidence", {"query": self.question[:500]})]

    def _answer(self, records: list[ToolRecord]) -> dict[str, Any]:
        conflicts = {
            c["id"]: c
            for r in records
            if r.tool == "detect_document_conflicts"
            for c in r.data.get("conflicts", ())
        }
        answer = answer_from_rules(self.asked, records, list(conflicts.values()))
        if answer and not self.asked.serials and answer.status in ("CONFIRMED", "NOT_APPLICABLE"):
            # The rules found something, but whether it answers the question needs an understanding of it.
            answer = answer.model_copy(
                update={
                    "status": "INSUFFICIENT_EVIDENCE",
                    "summary": f"{answer.summary} Whether that answers the question needs a language model, "
                    "and none is configured.",
                    "missing_information": ["A machine serial, or a configured language model"],
                }
            )
        if answer:
            return answer.model_dump()
        passages = [e for r in records if r.ok for e in r.envelope.get("evidence", ())]
        return {
            "kind": "DOCUMENT_FACT",
            "status": "INSUFFICIENT_EVIDENCE",
            "summary": "This question needs a language model to interpret it, and none is configured. "
            "The findings are the closest passages, not an answer.",
            "findings": [
                {"text": f"{e['document']}: {e['quote']}"[:800], "evidence_ids": [e["id"]]}
                for e in passages[:5]
            ],
            "missing_information": ["A part number and a machine serial, or a configured language model"],
            "recommended_next_action": "Name the part and the machine, or read the passages.",
        }


def _records(turns: Sequence[Turn]) -> list[ToolRecord]:
    asked = {c.id: c for t in turns if isinstance(t, ModelTurn) for c in t.calls}
    results = [r for t in turns if isinstance(t, ToolTurn) for r in t.results if r.name != "submit_answer"]
    return [ToolRecord(r.call_id, r.name, asked[r.call_id].arguments, json.loads(r.content)) for r in results]


def _turn(calls: list[tuple[str, dict[str, Any]]]) -> ModelTurn:
    return ModelTurn("", tuple(ToolCall(uuid4().hex, name, arguments) for name, arguments in calls), MODEL_ID)
