"""Contract for the versioned gold set in fixtures/evaluation."""

import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.contracts.enums import AnswerStatus, Applicability

GOLD_PATH = Path(__file__).parents[2] / "fixtures" / "evaluation" / "gold_v1.yaml"
HOLDOUT_PATH = GOLD_PATH.with_name("holdout_v1.yaml")
GOLD_SETS = {"development": GOLD_PATH, "holdout": HOLDOUT_PATH}

CaseFamily = Literal[
    "EXTRACTION", "SERIAL_APPLICABILITY", "SUPERSESSION", "CONFLICT", "INSUFFICIENT_EVIDENCE"
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseContext(_Strict):
    product_family: str | None = None
    machine_serial: str | None = None
    part_number: str | None = None
    revision: str | None = None


class NoticeRule(_Strict):
    """Expected outcome of checking one change notice against one machine and date."""

    change_ref: str
    result: Applicability


class GoldCase(_Strict):
    id: str = Field(pattern=r"^(EXT|SER|SUP|CON|INS)-\d\d$")
    family: CaseFamily
    question: str
    context: CaseContext = CaseContext()
    as_of_date: date
    expected_status: AnswerStatus
    expected_rule: NoticeRule | None = None
    expected_facts: dict[str, str | int | bool | list[str]] = {}
    gold_evidence_ids: list[str] = []
    missing_information: list[str] = []
    rationale: str

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.expected_status is AnswerStatus.INSUFFICIENT_EVIDENCE:
            if not self.missing_information:
                raise ValueError(f"{self.id}: an abstention must say what is missing")
        elif not self.gold_evidence_ids:
            raise ValueError(f"{self.id}: a determination needs gold evidence")
        if self.expected_status is AnswerStatus.REVIEW_REQUIRED and len(self.gold_evidence_ids) < 2:
            raise ValueError(f"{self.id}: a conflict needs evidence from both sides")
        return self


class Review(_Strict):
    """Who agreed to all expected answers. `labels` is a checksum of what they saw."""

    by: str = Field(min_length=1)
    on: date
    labels: str


def checksum(cases: Iterable[GoldCase]) -> str:
    text = json.dumps([c.model_dump(mode="json") for c in cases], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class GoldSet(_Strict):
    dataset_version: str
    corpus_version: str
    purpose: Literal["development", "holdout"] = "development"
    frozen: bool
    review: Review | None = None
    cases: list[GoldCase]

    @model_validator(mode="after")
    def _balanced(self) -> Self:
        ids = [c.id for c in self.cases]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate case ids")
        counts = Counter(c.family for c in self.cases)
        if self.purpose == "development" and (set(counts.values()) != {10} or len(counts) != 5):
            raise ValueError(f"expected five families of ten cases, got {dict(counts)}")
        if self.frozen and (self.review is None or self.review.labels != checksum(self.cases)):
            raise ValueError("frozen, but these are not the reviewed labels: review them again")
        return self


def load_gold_set(path: Path = GOLD_PATH) -> GoldSet:
    return GoldSet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
