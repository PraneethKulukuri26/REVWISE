"""Write the results in docs/benchmark-results.json as tables into the README and the evaluation report.

uv run python -m packages.evaluation.report
"""

import json
from typing import Any

from packages.config import ROOT

START, END = "<!-- results -->", "<!-- end of results -->"
NAMES = {"development": "Development", "holdout": "Holdout"}


def share(value: list[int]) -> str:
    return f"{value[0]} of {value[1]}"


def table(rows: list[list[str]]) -> str:
    lines = [f"| {' | '.join(row)} |" for row in rows]
    return "\n".join([lines[0], "|" + "---|" * len(rows[0]), *lines[1:]])


def short(runs: dict[tuple[str, str], dict[str, Any]], models: list[str]) -> str:
    head = ["Model", "50 development questions", "20 holdout questions", "Unsafe answers", "Typical time"]
    rows = [head]
    for model in models:
        both = [runs[model, purpose]["metrics"] for purpose in NAMES if (model, purpose) in runs]
        passed = [
            share(runs[model, p]["metrics"]["passed"]) if (model, p) in runs else "not run" for p in NAMES
        ]
        unsafe = str(sum(m["unsafe"] for m in both))
        rows.append([model, *passed, unsafe, f"{both[0]['seconds_p50']} s"])
    return table(rows)


def full(runs: dict[tuple[str, str], dict[str, Any]], models: list[str]) -> str:
    measures = [
        ("Passed", lambda m: share(m["passed"])),
        ("Unsafe answers", lambda m: str(m["unsafe"])),
        ("Facts stated correctly", lambda m: share(m["facts"])),
        ("Right evidence cited", lambda m: share(m["evidence"])),
        ("No answer", lambda m: str(m["failed"])),
        ("Sent back by the checks", lambda m: str(m["corrected"])),
        ("Replaced by the rules' answer", lambda m: str(m["replaced_by_rules"])),
        ("Valid tool calls", lambda m: share(m["tool_success"])),
        ("Typical time, slowest 5%", lambda m: f"{m['seconds_p50']} s, over {m['seconds_p95']} s"),
        (
            "Estimated API cost",
            lambda m: f"${m['estimated_api_cost']:.2f}" if m["estimated_api_cost"] is not None else "–",
        ),
    ]
    parts = []
    for purpose, name in NAMES.items():
        shown = [m for m in models if (m, purpose) in runs]
        metrics = [runs[m, purpose]["metrics"] for m in shown]
        rows = [["", *shown]] + [[label, *(read(m) for m in metrics)] for label, read in measures]
        families = sorted({f for m in metrics for f in m["families"]})
        rows += [
            [f"· {f.lower().replace('_', ' ')}", *(share(m["families"][f]) for m in metrics)]
            for f in families
        ]
        parts.append(f"### {name} questions\n\n{table(rows)}")
    return "\n\n".join(parts)


def targets(runs: dict[tuple[str, str], dict[str, Any]], models: list[str]) -> str:
    """The targets of the project report (section 9) that the 50 development questions can measure."""

    def at_least(limit: float, value: list[int]) -> str:
        return share(value) + ("" if value[0] >= limit * value[1] else " (missed)")

    measures = [
        ("Serial applicability", "at least 98%",
         lambda m: at_least(0.98, m["families"]["SERIAL_APPLICABILITY"])),
        ("Conflicts found", "at least 90%", lambda m: at_least(0.90, m["families"]["CONFLICT"])),
        ("Declines when evidence is missing", "at least 95%",
         lambda m: at_least(0.95, m["families"]["INSUFFICIENT_EVIDENCE"])),
        ("Valid tool calls", "at least 98%", lambda m: at_least(0.98, m["tool_success"])),
        ("Typical time", "at most 12 s",
         lambda m: f"{m['seconds_p50']} s" + ("" if m["seconds_p50"] <= 12 else " (missed)")),
        ("Cost per question", "no target", lambda m: "–" if m["estimated_api_cost"] is None
         else f"${m['estimated_api_cost'] / m['passed'][1]:.2f}"),
    ]  # fmt: skip
    shown = [m for m in models if (m, "development") in runs]
    rows = [["", "Target", *shown]]
    rows += [
        [name, target, *(read(runs[m, "development"]["metrics"]) for m in shown)]
        for name, target, read in measures
    ]
    return f"### Against the targets\n\n{table(rows)}"


def main() -> None:
    data = json.loads((ROOT / "docs" / "benchmark-results.json").read_text(encoding="utf-8"))
    runs = {(r["model"], r["versions"].get("purpose", "development")): r for r in data["runs"]}
    models = sorted({m for m, _ in runs}, key=lambda m: -sum(
        r["metrics"]["passed"][0] for (name, _), r in runs.items() if name == m))  # fmt: skip
    for path, text in (
        ("README.md", short(runs, models)),
        ("docs/evaluation.md", f"{full(runs, models)}\n\n{targets(runs, models)}"),
    ):
        file = ROOT / path
        before, _, after = file.read_text(encoding="utf-8").partition(START)
        after = after.partition(END)[2] or after
        file.write_text(f"{before}{START}\n\n{text}\n\n{END}{after}", encoding="utf-8", newline="\n")
        print("updated", path)


if __name__ == "__main__":
    main()
