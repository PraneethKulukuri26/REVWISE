"""Let another language model answer the benchmark questions from the raw files alone.

uv run python -m packages.evaluation.second_reading --provider gemini

It sees no expected answers and uses none of our extraction, rules or tools, so a mistake shared by the
labels and the rules can show up. It finds candidates for a closer look. It does not replace a person's
review, and no label is ever changed because of it.
"""

import argparse
import asyncio
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pymupdf
from openpyxl import load_workbook

from packages.agent.provider import ModelProvider, ToolSpec, UserTurn
from packages.agent.runner import model_named, provider_named
from packages.contracts.enums import AnswerStatus
from packages.contracts.evaluation import GOLD_SETS, GoldCase, load_gold_set
from packages.domain.corpus import FIXTURES

RESULT = GOLD_SETS["development"].with_name("second_reading.json")
SYSTEM = """You are an engineer who labels questions about pump service documents. Use only the documents given. \
For every question choose one status:
CONFIRMED: the current documents answer the question, also when a question of fact is answered with "no".
NOT_APPLICABLE: the notice, part or revision asked about does not apply to this machine or date.
REVIEW_REQUIRED: documents that are current on the date disagree about what is asked, so a person must decide.
INSUFFICIENT_EVIDENCE: something needed is missing or unclear, such as the serial number, which part is meant, or \
the documents do not say.
Documents: a newer released version replaces older ones of the same document. Drafts and parts in review do not \
count as valid sources. A question about what one named document says is answered from that document, also if \
others disagree. An approved change notice counts from its effective date.
Reply with every question id, the status, the facts that answer it, and a one-sentence reason naming the documents."""  # noqa: E501
_LABEL = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "status": {"type": "string", "enum": [s.value for s in AnswerStatus]},
        "facts": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["id", "status", "facts", "reason"],
    "additionalProperties": False,
}
SUBMIT = ToolSpec(
    "submit_labels",
    "Hand in the labels for all questions in one call.",
    {
        "type": "object",
        "properties": {"labels": {"type": "array", "items": _LABEL}},
        "required": ["labels"],
        "additionalProperties": False,
    },
)


def raw_documents(folder: Path = FIXTURES / "documents") -> str:
    """The files as plain text, read without our own extraction."""
    parts = []
    for file in sorted(folder.iterdir()):
        if file.suffix == ".pdf":
            with pymupdf.open(file) as pdf:
                text = "\n".join(f"--- page {i} ---\n{p.get_text()}" for i, p in enumerate(pdf, 1))
        elif file.suffix == ".csv":
            text = file.read_text(encoding="utf-8")
        else:
            rows = load_workbook(file).active.iter_rows(values_only=True)
            text = "\n".join(" | ".join("" if c is None else str(c) for c in row) for row in rows)
        parts.append(f"===== {file.name} =====\n{text}")
    return "\n\n".join(parts)


def task(cases: Sequence[GoldCase], documents: str) -> str:
    """Only what a user would give. Never the expected answer or the reason for it."""
    questions = [
        {"id": c.id, "question": c.question, "selected": c.context.model_dump(exclude_none=True),
         "date": c.as_of_date.isoformat()}
        for c in cases
    ]  # fmt: skip
    return f"{documents}\n\nQuestions:\n" + "\n".join(json.dumps(q, ensure_ascii=False) for q in questions)


async def read(provider: ModelProvider, cases: Sequence[GoldCase], batches: int = 4) -> dict[str, Any]:
    documents = raw_documents()
    turns = [(UserTurn(task(cases[i::batches], documents)),) for i in range(batches)]
    replies = await asyncio.gather(*(provider.next_turn(SYSTEM, t, (SUBMIT,)) for t in turns))
    wanted, found = {c.id for c in cases}, {}
    for call in (c for r in replies for c in r.calls if c.name == SUBMIT.name):
        for label in (call.arguments or {}).get("labels", ()):
            if label.get("id") in wanted:
                found[label["id"]] = {k: label.get(k) for k in ("status", "facts", "reason")}
    return dict(sorted(found.items()))


def differences(labels: dict[str, Any], cases: Sequence[GoldCase]) -> list[str]:
    return [c.id for c in cases if labels.get(c.id, {}).get("status") != c.expected_status]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", choices=("anthropic", "gemini", "claude-code"), required=True)
    args = parser.parse_args()
    cases = [c for path in GOLD_SETS.values() for c in load_gold_set(path).cases]
    labels = asyncio.run(read(provider_named(args.provider, "", {}), cases))
    result = {"model": model_named(args.provider), "read_on": date.today().isoformat(), "labels": labels}
    text = json.dumps(result, ensure_ascii=False, indent=1) + "\n"
    RESULT.write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(labels)} of {len(cases)} read. Different status: {differences(labels, cases) or 'none'}")


if __name__ == "__main__":
    main()
