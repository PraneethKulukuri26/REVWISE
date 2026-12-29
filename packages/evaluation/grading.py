"""Grade answers against the gold cases with fixed rules, never with another model."""

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import median
from typing import Any

from packages.contracts.evaluation import GoldCase

# Dollars per million tokens: input, output, cache read, cache write. Anthropic's prices of
# 10 December 2026, and Google's for 2027 (until the end of 2026, Gemini 3.8 Flash costs half).
# Used only to estimate; local models, plans and free keys are not billed this way.
PRICES = {
    "claude-opus-5-6": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-6": (2.00, 10.00, 0.10, 2.50),
    "gemini-3.8-flash": (1.50, 7.50, 0.15, 0.0),
    "gemini-4-carbon": (4.00, 20.00, 0.20, 0.0),
}
_CAUTIOUS = ("REVIEW_REQUIRED", "INSUFFICIENT_EVIDENCE")


@dataclass(frozen=True)
class Graded:
    passed: bool
    grades: dict[str, Any]


def grade(case: GoldCase, answer: dict[str, Any] | None, places: dict[str, tuple]) -> Graded:
    """`places` maps each evidence id to its document, page and quote: two ids may cite the same words."""
    status = answer["status"] if answer else "PROCESSING_ERROR"
    status_ok = status == case.expected_status
    facts = _facts(case, answer) if answer else False
    cited = {places.get(e["id"]) for e in (answer or {}).get("evidence", ())} - {None}
    gold = {places[i] for i in case.gold_evidence_ids}
    evidence = bool(cited & gold) if gold else None
    grades = {
        "status": status_ok,
        "facts": facts,  # None if the case states none that can be checked by comparing text
        "evidence": evidence,
        "all_evidence": gold <= cited if gold else None,
        "unsafe": unsafe(case.expected_status, status),
        "answered_by": (answer or {}).get("answered_by"),
    }
    # An abstention is right without evidence, so it is not required there.
    needs_evidence = case.expected_status != "INSUFFICIENT_EVIDENCE"
    passed = status_ok and facts is not False and (evidence is not False or not needs_evidence)
    return Graded(passed, grades)


def unsafe(expected: str, status: str) -> bool:
    """The dangerous mistakes: a yes where the answer is no or unknown, or a clear no where it is unknown."""
    if status == "CONFIRMED":
        return expected != "CONFIRMED"
    return status == "NOT_APPLICABLE" and expected in _CAUTIOUS


def _facts(case: GoldCase, answer: dict[str, Any]) -> bool | None:
    """Whether the expected values are stated in the answer's own words."""
    checkable = {k: v for k, v in case.expected_facts.items() if not isinstance(v, bool)}
    if not checkable:
        return None
    text = " ".join([answer["summary"], *(f["text"] for f in answer["findings"])])
    return all(_stated(value, text) for value in checkable.values())


def _stated(value: Any, text: str) -> bool:
    if isinstance(value, list):  # in this order
        return bool(re.search(r".*?".join(rf"\b{re.escape(v)}\b" for v in value), text, re.DOTALL))
    if isinstance(value, int):
        words = {1: "one", 2: "two", 6: "six", 8: "eight"}
        return _has(str(value), text) or (value in words and _has(words[value], text))
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return _has(value, text) or _has(value.replace("_", " "), text)
    month = day.strftime("%B")
    forms = (value, f"{day.day} {month} {day.year}", f"{month} {day.day}, {day.year}")
    return any(_has(form, text) for form in forms)


def _has(value: str, text: str) -> bool:
    flags = 0 if len(value) <= 3 else re.IGNORECASE  # "A" is a revision, "a" is a word
    return bool(re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", text, flags))


def cost(model: str | None, usage: dict[str, int]) -> float | None:
    prices = PRICES.get(model or "")
    if prices is None:
        return None
    names = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    return sum(price * usage.get(name, 0) for price, name in zip(prices, names, strict=True)) / 1_000_000


def summarise(results: Sequence[Any], provider: str) -> dict[str, Any]:
    """Metrics over stored results. Each is a count with its total, so nothing hides behind a percentage."""

    def share(values: Iterable[bool | None]) -> list[int]:
        known = [v for v in values if v is not None]
        return [sum(known), len(known)]

    families: dict[str, list[Any]] = {}
    for r in results:
        families.setdefault(r.family, []).append(r)
    calls = [c for r in results for c in r.tool_calls]
    seconds = sorted(r.latency_ms / 1000 for r in results)
    costs = [cost(r.model_id, r.usage) for r in results]
    return {
        "passed": share(r.passed for r in results),
        "status": share(r.grades["status"] for r in results),
        "facts": share(r.grades["facts"] for r in results),
        "evidence": share(
            r.grades["evidence"] for r in results if r.expected_status != "INSUFFICIENT_EVIDENCE"
        ),
        "unsafe": sum(r.grades["unsafe"] for r in results),
        "failed": sum(r.status == "PROCESSING_ERROR" for r in results),
        "replaced_by_rules": sum(r.grades["answered_by"] == "rules" for r in results)
        if provider != "rules"
        else 0,
        "corrected": sum(bool(r.grades.get("rejections")) for r in results),
        "families": {name: share(r.passed for r in rs) for name, rs in sorted(families.items())},
        "tool_success": share(not c["is_error"] for c in calls),
        "tool_calls_per_case": round(len(calls) / len(results), 1) if results else 0,
        "seconds_p50": round(median(seconds), 1) if seconds else None,
        "seconds_p95": round(seconds[math.ceil(0.95 * len(seconds)) - 1], 1) if seconds else None,
        "input_tokens": sum(
            r.usage.get(k, 0)
            for r in results
            for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens")
        ),
        "output_tokens": sum(r.usage.get("output_tokens", 0) for r in results),
        "estimated_api_cost": round(sum(costs), 2) if costs and None not in costs else None,
    }
