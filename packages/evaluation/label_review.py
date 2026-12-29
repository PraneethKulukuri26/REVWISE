"""Have a second person check the expected answers of the benchmark, then freeze them.

uv run python -m packages.evaluation.label_review sheet labels.xlsx
uv run python -m packages.evaluation.label_review freeze labels.xlsx --reviewer "Name or role"

The reviewer first answers the questions without seeing the expected answers, then compares. Freezing needs a
"yes" for every question, and it stores a checksum: whoever edits a frozen label later has to have it reviewed
again.
"""

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from packages.contracts.enums import AnswerStatus
from packages.contracts.evaluation import GOLD_SETS, GoldCase, checksum, load_gold_set
from packages.domain.corpus import Corpus
from packages.evaluation.second_reading import RESULT

ANSWER, COMPARE = "1 Your answers", "2 Compare"
GUIDE = """How to review the expected answers
Someone other than the author of the questions should do this. It takes about two hours.
1. Open the files in fixtures/synthetic_oem/documents. Do not use REVWISE itself.
2. On the first sheet, answer every question from those files. Choose a status and write the answer in a few words.
3. Only then go to the second sheet. It shows the expected answer and where it is said to stand.
4. Write "yes" if the expected answer is right, or "no" and why. If you had answered differently, look again: a "no" is just as useful as a "yes".
Yellow rows: another language model that saw only the files chose a different status. Look at them with extra care.
What the statuses mean
CONFIRMED: the current documents answer the question, also when a question of fact is answered with "no".
NOT_APPLICABLE: the notice, part or revision asked about does not apply to this machine or date.
REVIEW_REQUIRED: current documents disagree, so a person must decide.
INSUFFICIENT_EVIDENCE: something needed is missing or unclear, or the documents do not say.
Drafts, and parts in review, are not valid sources. A question about what one named document says is answered from that document, even if others disagree."""  # noqa: E501


def make_sheet(file: Path) -> None:
    corpus, second = Corpus(), json.loads(RESULT.read_text(encoding="utf-8"))["labels"]
    titles = {v.id: v for v in corpus.records if type(v).__name__ == "DocumentVersion"}
    book = Workbook()
    guide = book.active
    guide.title = "Read me"
    for line in GUIDE.split("\n"):
        guide.append([line])
    guide.column_dimensions["A"].width = 130
    answers = _sheet(book, ANSWER, {"Id": 9, "Question": 70, "Selected": 34, "Date": 12, "Your status": 26,
                                    "Your answer": 60})  # fmt: skip
    compare = _sheet(book, COMPARE, {"Id": 9, "Question": 60, "Expected status": 26, "Expected facts": 34,
                                     "Where it stands": 70, "Reason": 50, "Right? (yes/no)": 16,
                                     "Comment": 50})  # fmt: skip
    cases = [c for path in GOLD_SETS.values() for c in load_gold_set(path).cases]
    for case in cases:
        selected = ", ".join(str(v) for v in case.context.model_dump(exclude_none=True).values())
        answers.append([case.id, case.question, selected, case.as_of_date.isoformat(), None, None])
        compare.append([case.id, case.question, case.expected_status.value, _facts(case),
                        "\n".join(_place(corpus, titles, id) for id in case.gold_evidence_ids),
                        case.rationale, None, None])  # fmt: skip
        if second.get(case.id, {}).get("status", case.expected_status) != case.expected_status:
            for cell in compare[compare.max_row]:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    _choices(answers, "E", [s.value for s in AnswerStatus], len(cases))
    _choices(compare, "G", ["yes", "no"], len(cases))
    for sheet in book:
        for row in sheet.iter_rows():
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
    book.save(file)


def _sheet(book: Workbook, title: str, columns: dict[str, int]) -> Any:
    sheet = book.create_sheet(title)
    sheet.append(list(columns))
    for cell, width in zip(sheet[1], columns.values(), strict=True):
        cell.font = Font(bold=True)
        sheet.column_dimensions[cell.column_letter].width = width
    sheet.freeze_panes = "C2"
    return sheet


def _choices(sheet: Any, column: str, values: list[str], count: int) -> None:
    rule = DataValidation(type="list", formula1=f'"{",".join(values)}"', allow_blank=True)
    sheet.add_data_validation(rule)
    rule.add(f"{column}2:{column}{count + 1}")


def _facts(case: GoldCase) -> str:
    facts = [f"{k.replace('_', ' ')}: {v}" for k, v in case.expected_facts.items()]
    if case.expected_rule:
        facts.append(f"{case.expected_rule.change_ref}: {case.expected_rule.result.value}")
    if case.missing_information:
        facts.append("missing: " + ", ".join(case.missing_information).replace("_", " "))
    return "\n".join(facts)


def _place(corpus: Corpus, versions: dict[str, Any], evidence_id: str) -> str:
    claim = corpus.claims[evidence_id]
    page = corpus.pages[claim.page_id]
    version = versions[page.document_version_id]
    return f"{version.filename}, {page.sheet_name or f'page {page.number}'}: {claim.quote}"


def verdicts(file: Path) -> dict[str, tuple[str, str]]:
    rows = load_workbook(file)[COMPARE].iter_rows(min_row=2, values_only=True)
    return {r[0]: (str(r[6] or "").strip().lower(), str(r[7] or "").strip()) for r in rows if r[0]}


def freeze(file: Path, reviewer: str, today: date, paths: dict[str, Path] | None = None) -> list[str]:
    """Returns what stands in the way. Changes nothing unless every answer was agreed to."""
    given, open_points = verdicts(file), []
    paths = paths or GOLD_SETS
    sets = {path: load_gold_set(path) for path in paths.values()}
    for case in (c for s in sets.values() for c in s.cases):
        verdict, comment = given.get(case.id, ("", ""))
        if verdict != "yes":
            why = "no verdict" if not verdict else f"{verdict}: {comment or 'no comment given'}"
            open_points.append(f"{case.id}: {why}")
    if open_points:
        return open_points
    for path, gold in sets.items():
        review = json.dumps({"by": reviewer, "on": today.isoformat(), "labels": checksum(gold.cases)},
                            ensure_ascii=False)  # fmt: skip
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"^review: .*\n", "", text, flags=re.M)
        text = re.sub(r"^frozen: .*$", lambda _: f"frozen: true\nreview: {review}", text, count=1, flags=re.M)  # noqa: B023
        path.write_text(text, encoding="utf-8", newline="\n")
        load_gold_set(path)
    return []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("sheet", "freeze"))
    parser.add_argument("file", type=Path)
    parser.add_argument("--reviewer", help="name or role; stored in the question files, which are public")
    args = parser.parse_args()
    if args.action == "sheet":
        if args.file.exists():
            sys.exit(f"{args.file} already exists. It may contain a review, so it is not overwritten.")
        make_sheet(args.file)
        print(f"Wrote {args.file}. Give it to someone who did not write the questions.")
    elif not args.reviewer:
        sys.exit("State who reviewed: --reviewer NAME")
    elif open_points := freeze(args.file, args.reviewer, date.today()):
        sys.exit("Not frozen:\n" + "\n".join(open_points))
    else:
        print("Frozen. Benchmark runs from now on count as reviewed.")


if __name__ == "__main__":
    main()
