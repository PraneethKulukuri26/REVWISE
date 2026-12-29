import hashlib
import json
import re

from fastapi.testclient import TestClient

from packages.agent.provider import ModelTurn, ToolCall, ToolTurn, Usage
from packages.domain.corpus import FIXTURES

DOCUMENTS = FIXTURES / "documents"
API = "/api/v1"


class FakeEmbedder:
    """Texts that share words are close. Predictable, and needs no download."""

    name = "fake"

    def query(self, text: str) -> list[float]:
        vector = [0.0] * 384
        for word in re.findall(r"\w+", text.lower()):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 384] += 1.0
        return vector if any(vector) else [1.0] * 384

    def passages(self, texts) -> list[list[float]]:
        return [self.query(t) for t in texts]


def send(client: TestClient, name: str, data: bytes | None = None, **details: str):
    content = (DOCUMENTS / name).read_bytes() if data is None else data
    return client.post(f"{API}/documents", files={"file": (name, content)}, data=details)


class ScriptedModel:
    """A stand-in for a language model. Each step is a list of (tool, arguments), a text, or an exception.

    An argument may be a function of the tool results so far, to cite evidence as a real model would.
    """

    name = "scripted"

    def __init__(self, *steps) -> None:
        self.steps, self.seen, self.tools = list(steps), [], []

    async def next_turn(self, system, turns, tools) -> ModelTurn:
        self.seen, self.tools = list(turns), [t.name for t in tools]
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]  # the last step repeats
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, str):
            return ModelTurn(step, (), "scripted-1", Usage(10, 5))
        results = [json.loads(r.content) for t in turns if isinstance(t, ToolTurn) for r in t.results
                   if r.content.startswith("{")]  # fmt: skip
        calls = tuple(
            ToolCall(f"c{len(turns)}_{i}", name, arguments(results) if callable(arguments) else arguments)
            for i, (name, arguments) in enumerate(step)
        )
        return ModelTurn("", calls, "scripted-1", Usage(10, 5))

    @property
    def replies(self) -> list[str]:
        """Everything the loop sent back to the model."""
        return [r.content for t in self.seen if isinstance(t, ToolTurn) for r in t.results]


def answer(status: str, summary: str = "See the findings.", kind: str = "DECISION", /, **changes):
    """A submit_answer call that cites everything the tools returned."""

    def build(results: list[dict]) -> dict:
        ids = [i for r in results for i in r.get("evidence_refs", ())][:20]
        return {
            "kind": kind,
            "status": status,
            "summary": summary,
            "findings": [{"text": "The documents say so.", "evidence_ids": ids}] if ids else [],
            "missing_information": ["machine_serial"] if status == "INSUFFICIENT_EVIDENCE" else [],
            "recommended_next_action": "",
        } | changes

    return ("submit_answer", build)
