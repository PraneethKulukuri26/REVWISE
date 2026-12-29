"""The review of the expected answers, the second reading, and whether benchmark runs may be compared."""

import asyncio
import json
import shutil
from datetime import date

import pytest
from openpyxl import load_workbook

from packages.agent.provider import ModelTurn, ToolCall
from packages.contracts.evaluation import GOLD_SETS, GoldSet, checksum, load_gold_set
from packages.evaluation import second_reading as second
from packages.evaluation.label_review import ANSWER, COMPARE, freeze, make_sheet
from packages.evaluation.report import comparability

CASES = [c for path in GOLD_SETS.values() for c in load_gold_set(path).cases]


@pytest.fixture(scope="module")
def sheet(tmp_path_factory):
    file = tmp_path_factory.mktemp("labels") / "labels.xlsx"
    make_sheet(file)
    return file


@pytest.fixture
def copies(tmp_path):
    return {name: shutil.copy(path, tmp_path / path.name) for name, path in GOLD_SETS.items()}


def fill(sheet, to, **verdicts):
    book = load_workbook(sheet)
    for row in book[COMPARE].iter_rows(min_row=2):
        row[6].value = verdicts.get(row[0].value.replace("-", "_"), "yes")
    book.save(to)
    return to


def test_the_reviewer_answers_before_seeing_the_expected_answers(sheet):
    book = load_workbook(sheet)
    assert book.sheetnames.index(ANSWER) < book.sheetnames.index(COMPARE)
    first = [[c.value for c in row] for row in book[ANSWER].iter_rows(min_row=2)]
    assert [row[0] for row in first] == [c.id for c in CASES]
    assert all(row[4:] == [None, None] for row in first)
    marked = {r[0].value for r in book[COMPARE].iter_rows(min_row=2) if r[0].fill.fgColor.rgb == "00FFF2CC"}
    assert marked == {"CON-10", "INS-03"}


def test_only_a_complete_agreement_freezes_the_labels(sheet, copies, tmp_path):
    before = {p: p.read_text(encoding="utf-8") for p in copies.values()}
    day = date(2027, 1, 5)
    assert len(freeze(sheet, "Reviewer", day, copies)) == 70
    assert freeze(fill(sheet, tmp_path / "a.xlsx", CON_10="no"), "Reviewer", day, copies) == [
        "CON-10: no: no comment given"
    ]
    assert {p: p.read_text(encoding="utf-8") for p in copies.values()} == before
    assert freeze(fill(sheet, tmp_path / "b.xlsx"), 'QA: "lead"', day, copies) == []
    for path in copies.values():
        gold = load_gold_set(path)
        assert gold.frozen and (gold.review.by, gold.review.on) == ('QA: "lead"', day)
    assert freeze(tmp_path / "b.xlsx", "Second", day, copies) == []  # a new review replaces the old one
    assert load_gold_set(copies["holdout"]).review.by == "Second"


def test_a_frozen_label_cannot_be_edited_unnoticed(sheet, copies, tmp_path):
    freeze(fill(sheet, tmp_path / "a.xlsx"), "Reviewer", date(2027, 1, 5), copies)
    path = copies["development"]
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("expected_facts: {revision: B}", "expected_facts: {revision: C}", 1), "utf-8"
    )
    with pytest.raises(ValueError, match="review them again"):
        load_gold_set(path)
    with pytest.raises(ValueError, match="review them again"):
        GoldSet.model_validate(load_gold_set().model_dump() | {"frozen": True})


def test_the_checksum_covers_every_part_of_a_label():
    case = CASES[0]
    for change in (
        {"question": "?"},
        {"rationale": "?"},
        {"expected_facts": {}},
        {"gold_evidence_ids": ["x"]},
    ):
        assert checksum([case.model_copy(update=change)]) != checksum([case])


def test_the_second_reader_sees_only_files_and_questions():
    asked = []

    class Reader:
        name = "reader"

        async def next_turn(self, system, turns, tools):
            asked.append(turns[0].text)
            ids = [json.loads(q)["id"] for q in turns[0].text.partition("Questions:\n")[2].split("\n")]
            labels = [{"id": i, "status": "CONFIRMED", "facts": "f", "reason": "r"} for i in [*ids, "EXT-99"]]
            return ModelTurn("", (ToolCall("c", "submit_labels", {"labels": labels}),), "m")

    found = asyncio.run(second.read(Reader(), CASES))
    assert set(found) == {c.id for c in CASES} and len(asked) == 4
    text = "\n".join(asked)
    assert "SEAL-204 Revision C supersedes Revision B" in text and "PX40-machine-register.csv" in text
    questions = "".join(a.partition("Questions:\n")[2] for a in asked)
    assert "expected" not in questions and "evidence" not in questions
    assert not [c.id for c in CASES if c.rationale in text]


def test_the_stored_second_reading_is_complete():
    stored = json.loads(second.RESULT.read_text(encoding="utf-8"))
    assert set(stored["labels"]) == {c.id for c in CASES}
    assert sorted(second.differences(stored["labels"], CASES)) == ["CON-10", "INS-03"]


def test_runs_on_different_versions_are_not_presented_as_comparable():
    def run(checks, reviewed=True):
        return {"versions": {"checks": checks, "purpose": "development", "gold_set_reviewed": reviewed}}

    same = {("a", "development"): run("checks-6"), ("b", "development"): run("checks-6")}
    assert comparability(same).startswith(
        "All models ran on the same versions"
    ) and "No second" not in comparability(same)
    mixed = same | {("b", "development"): run("checks-5", False)}
    assert "checks: a checks-6, b checks-5" in comparability(mixed)
    assert "No second person has reviewed" in comparability(mixed)
