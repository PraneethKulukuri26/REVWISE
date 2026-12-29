"""Check a model's answer against what the tools really returned.

The model explains; the rules decide. An answer may be more cautious than the rules, never less.
"""

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from packages.contracts.enums import AnswerStatus as Status
from packages.extraction.extractors import SERIAL
from packages.retrieval.passages import identifiers

CHECK = "check_serial_applicability"
# Change it with every change to what is accepted, unless it concerns only questions with chosen documents:
# the benchmark, whose results this version describes, has none.
CHECKS_VERSION = "checks-6"
_NAMES_A_SOURCE = re.compile(
    r"\b(catalog(ue)?|manual|bom|bill of materials|part master|register|export|draft|ecn-?\d*|notice)\b", re.I
)
# Codes are upper case or digits, so that "revision of" is not read as one.
_REVISION = re.compile(r"\b(?:[Rr]ev(?:ision)?|REV(?:ISION)?)\.? ([A-Z0-9]{1,4})\b")
# "The new C seal, SEAL-204": probably a revision, but not certainly. "A" and "I" are ordinary words.
_POSSIBLE_REVISION = re.compile(r"(?<![\w'-])([B-HJ-Z]|[A-Z]\d)(?![\w'-])")
_DOCUMENT_REVISION = re.compile(r"\b(?:catalog(?:ue)?|manual) rev(?:ision)?\.? \w+", re.IGNORECASE)
_REVIEW_ACTION = "Open an engineering review. Do not issue instructions or order parts until it is decided."
_REVIEW_OPEN = (
    "Wait for the engineering review. Do not issue instructions or order parts until it is decided."
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Finding(_Strict):
    text: str = Field(min_length=1, max_length=800)
    evidence_ids: list[str] = Field(max_length=20)


class SubmittedAnswer(_Strict):
    """Finish the investigation with this answer."""

    kind: Literal["DECISION", "DOCUMENT_FACT", "HISTORY"] = Field(
        description="DECISION: whether or which part, revision, notice or procedure applies, or how many are "
        "needed. DOCUMENT_FACT: only what one named document or record says. HISTORY: which revisions exist, "
        "or which replaced which."
    )
    status: Literal["CONFIRMED", "REVIEW_REQUIRED", "INSUFFICIENT_EVIDENCE", "NOT_APPLICABLE"]
    summary: str = Field(min_length=1, max_length=1500, description="The answer in one to three sentences")
    findings: list[Finding] = Field(max_length=15)
    missing_information: list[str] = Field(max_length=10, description="What is needed to answer, else empty")
    recommended_next_action: str = Field(max_length=500)


@dataclass(frozen=True)
class ToolRecord:
    id: str
    tool: str
    arguments: dict[str, Any]
    envelope: dict[str, Any]

    @property
    def ok(self) -> bool:
        return bool(self.envelope.get("ok"))

    @property
    def status(self) -> str | None:
        return (self.envelope.get("result") or {}).get("status")

    @property
    def data(self) -> dict[str, Any]:
        return (self.envelope.get("result") or {}).get("data") or {}


@dataclass(frozen=True)
class Asked:
    """What the question is about, read by code and not by the model."""

    serials: frozenset[str]
    subjects: frozenset[str]  # parts, notices and procedures
    revisions: frozenset[str]
    names_a_source: bool
    possible_revisions: frozenset[str] = frozenset()  # only filled if no revision is named clearly

    @classmethod
    def from_question(cls, question: str, context: dict[str, Any]) -> "Asked":
        names = {n for n in identifiers(question) if " " not in n}
        serials = {n for n in names if re.fullmatch(SERIAL, n) and not n.startswith("ECN-")}
        subjects = names - serials
        revisions = set(_REVISION.findall(_DOCUMENT_REVISION.sub(" ", question)))
        # The selected serial may be malformed, so it cannot be recognised by its form.
        selected = (
            ("machine_serial", serials),
            ("part_number", subjects),
            ("change_ref", subjects),
            ("revision", revisions),
        )
        for key, target in selected:
            if context.get(key):
                target.add(context[key].upper())
        source = bool(_NAMES_A_SOURCE.search(question))
        subjects -= serials
        a_part = any(not n.startswith(("ECN-", "SP-")) for n in subjects)
        possible = _POSSIBLE_REVISION.findall(question) if a_part and not revisions else ()
        return cls(frozenset(serials), frozenset(subjects), frozenset(revisions), source, frozenset(possible))


def _subject(record: ToolRecord) -> str:
    a = record.arguments
    return (a.get("part_number") or a.get("change_ref") or a.get("procedure_ref") or "").upper()


def _serial(record: ToolRecord) -> str:
    return (record.arguments.get("machine_serial") or "").upper()


def binding_checks(asked: Asked, records: Iterable[ToolRecord]) -> list[ToolRecord]:
    """The rule results that decide this question: the closest match to what was asked."""
    names = ("revision", "machine_serial", "as_of_date")
    latest = {
        (_subject(r), *(r.arguments.get(n) for n in names)): r for r in records if r.tool == CHECK and r.ok
    }
    # A check of another machine or part says nothing about this question, so it never counts.
    checks = [
        r
        for r in latest.values()
        if (not asked.serials or _serial(r) in asked.serials)
        and (not asked.subjects or _subject(r) in asked.subjects)
    ]
    if asked.revisions:
        # Only checks of a part can name a revision; notices and procedures always stay.
        exact = [r for r in checks if (r.arguments.get("revision") or "").upper() in asked.revisions]
        if exact:
            checks = [r for r in checks if r in exact or not r.arguments.get("part_number")]
    return checks


def _unsettled(asked: Asked, checks: list[ToolRecord]) -> dict[str, str | None]:
    """Possible revisions in the question that no check has confirmed, each with what its check returned."""
    result = {
        code: next((r.status for r in checks if (r.arguments.get("revision") or "").upper() == code), None)
        for code in sorted(asked.possible_revisions)
    }
    return {code: status for code, status in result.items() if status != "CONFIRMED"}


def _conflicting(records: Iterable[ToolRecord]) -> bool:
    return any(r.ok and r.tool == "detect_document_conflicts" and r.data.get("conflicts") for r in records)


def problems(
    answer: SubmittedAnswer,
    asked: Asked,
    records: list[ToolRecord],
    question: str,
    conflicts_exist: bool,
    chosen: Collection[str] = (),
) -> list[str]:
    """Why an answer cannot be accepted, written so that the model can correct it.

    `chosen` are the documents in which the user wants facts to be looked up, if not in all.
    """
    found = []
    checks = binding_checks(asked, records)
    at_serial = [r for r in checks if _serial(r) in asked.serials]
    # "Does not apply" is a decision, whatever the model calls its answer.
    decided = (
        answer.kind == "DECISION"
        or answer.status == "NOT_APPLICABLE"
        or bool(asked.serials and asked.subjects)
    )

    if asked.serials and asked.subjects and not at_serial:
        subjects = ", ".join(sorted(asked.subjects))
        serials = ", ".join(sorted(asked.serials))
        found.append(f"Call {CHECK} for {subjects} on {serials} before answering.")
    elif decided and answer.status in ("CONFIRMED", "NOT_APPLICABLE") and not checks:
        found.append(f"A decision needs a result of {CHECK}. Call it, or say what is missing.")
    if answer.kind == "HISTORY" and not any(r.ok and r.tool == "get_part_revision_history" for r in records):
        found.append("An answer about history needs a result of get_part_revision_history.")

    if decided and checks:
        statuses = {r.status for r in checks}
        if Status.REVIEW_REQUIRED in statuses:
            # "I cannot tell" stays possible, because the question may be about something the rules do not
            # cover, such as what is fitted today. The disagreement is still added to the answer.
            allowed = {"REVIEW_REQUIRED", "INSUFFICIENT_EVIDENCE"}
        else:
            allowed = statuses | {"REVIEW_REQUIRED", "INSUFFICIENT_EVIDENCE"}
            if conflicts_exist:  # such as a disputed quantity, which the check does not cover
                allowed -= {"CONFIRMED"}
        if answer.status not in allowed:
            also = " and current documents disagree about this part" if conflicts_exist else ""
            found.append(
                f"The status must be {' or '.join(sorted(allowed))}, because the rules returned "
                f"{', '.join(sorted(statuses))}{also}."
            )
        elif answer.status == "CONFIRMED":
            for code, status in _unsettled(asked, checks).items():
                found.append(
                    f"The status cannot be CONFIRMED: the rules returned {status} for Revision {code}."
                    if status
                    else f"The question mentions {code}. If that is a revision, call {CHECK} with revision "
                    f"{code}: a check without it does not answer the question."
                )
    elif answer.kind != "HISTORY" and answer.status == "CONFIRMED":
        if _conflicting(records) and not asked.names_a_source:
            found.append("The status must be REVIEW_REQUIRED, because current documents disagree about this.")
        elif conflicts_exist and not asked.names_a_source:
            found.append("Current documents disagree about this part. Call detect_document_conflicts first.")

    seen = {e["id"] for r in records for e in r.envelope.get("evidence", ())}
    cited = {i for f in answer.findings for i in f.evidence_ids}
    if unknown := sorted(cited - seen):
        found.append(f"These evidence ids were not returned by any tool: {', '.join(unknown[:5])}.")
    if chosen and not decided and answer.status == "CONFIRMED":
        outside = {
            e["document"]
            for r in records
            for e in r.envelope.get("evidence", ())
            if e["id"] in cited and e["document_id"] not in chosen
        }
        if outside:
            found.append(
                "The user wants this only from the chosen documents, not from "
                f"{', '.join(sorted(outside))}. Cite the chosen ones, or answer INSUFFICIENT_EVIDENCE "
                "if they do not say it."
            )
    if answer.status != "INSUFFICIENT_EVIDENCE":
        if not answer.findings:
            found.append("Give at least one finding with its evidence.")
        if any(not f.evidence_ids for f in answer.findings):
            found.append("Every finding needs at least one evidence id.")
    elif not answer.missing_information:
        found.append("Say what information is missing.")

    known = set(identifiers(question + " " + " ".join(str(r.envelope) + str(r.arguments) for r in records)))
    written = " ".join([answer.summary, *(f.text for f in answer.findings), answer.recommended_next_action])
    # Pairs such as "SEAL-204 REVISION B" are checked too, but only if the documents name such pairs that way.
    invented = sorted(n for n in identifiers(written) if n not in known and not _stated(n, records))
    if invented:
        found.append(f"These are not in the question or in any tool result: {', '.join(invented[:5])}.")
    return found


def _stated(name: str, records: list[ToolRecord]) -> bool:
    """Whether a part and revision occur together in a result that keeps them in separate fields."""
    part, _, revision = name.partition(" REVISION ")
    word = re.compile(rf"\b{re.escape(revision)}\b")
    texts = (str(r.envelope).upper() for r in records)
    return bool(revision) and any(part in text and word.search(text) for text in texts)


def complete(
    answer: SubmittedAnswer,
    records: list[ToolRecord],
    conflicts: list[dict[str, Any]],
    assumptions: list[str],
    warnings: list[str],
    answered_by: str,
) -> dict[str, Any]:
    """The stored answer. Conflicts, evidence and warnings come from the tools, not from the model."""
    evidence = {e["id"]: e for r in records for e in r.envelope.get("evidence", ())}
    cited = dict.fromkeys(i for f in answer.findings for i in f.evidence_ids)
    cited |= dict.fromkeys(i for c in conflicts for s in c["statements"] for i in s["evidence_ids"])
    review = answer.status == "REVIEW_REQUIRED"
    opened = any(r.ok and r.tool == "create_engineering_review" for r in records)
    action = _REVIEW_OPEN if opened else _REVIEW_ACTION
    if conflicts and not review:
        parts = ", ".join(dict.fromkeys(c["part_number"] for c in conflicts))
        warnings = [f"Current documents disagree about {parts}. This answer does not settle that.", *warnings]
    return {
        "status": answer.status,
        "summary": answer.summary,
        "findings": [f.model_dump() for f in answer.findings],
        "conflicts": conflicts,
        "evidence": [evidence[i] for i in cited if i in evidence],
        "assumptions": assumptions,
        "warnings": list(dict.fromkeys(warnings)),
        "missing_information": answer.missing_information,
        "recommended_next_action": action if review else answer.recommended_next_action,
        "rule_trace_ids": [r.id for r in records if r.tool == CHECK and r.ok],
        "answered_by": answered_by,
    }


def _disputed(conflicts: list[dict[str, Any]]) -> SubmittedAnswer:
    subjects = [f"the {c['about'].lower().replace('_', ' ')} of {c['part_number']}" for c in conflicts]
    statements = [s for c in conflicts for s in c["statements"]]
    return SubmittedAnswer(
        kind="DECISION",
        status="REVIEW_REQUIRED",
        summary=f"Current documents disagree about {', '.join(subjects)}."[:1500],
        findings=[
            Finding(text=f"{s['document']}: {s['says']}.", evidence_ids=s["evidence_ids"][:20])
            for s in statements[:15]
        ],
        missing_information=[],
        recommended_next_action="",
    )


def answer_from_rules(
    asked: Asked, records: list[ToolRecord], conflicts: list[dict[str, Any]]
) -> SubmittedAnswer | None:
    """The rules' own words, for when no acceptable model answer exists. None if there is no rule result."""
    checks = binding_checks(asked, records)
    if not checks:
        return None
    order = ["REVIEW_REQUIRED", "INSUFFICIENT_EVIDENCE", "NOT_APPLICABLE", "CONFIRMED"]
    status = min((r.status for r in checks), key=order.index)
    if status == "CONFIRMED" and conflicts:  # such as a disputed quantity, which the check does not cover
        return _disputed(conflicts)
    unsettled = _unsettled(asked, checks) if status == "CONFIRMED" else {}
    if unsettled:
        status = "INSUFFICIENT_EVIDENCE"
    findings, missing, summaries = [], [], []
    for r in checks:
        summary = r.data.get("summary")
        if summary is None:  # a change notice
            word = {"APPLICABLE": "applies", "NOT_APPLICABLE": "does not apply"}.get(r.data["applicability"])
            target = r.arguments.get("machine_serial") or "an unnamed machine"
            summary = (
                f"{r.data['change_ref']} {word} to {target}"
                if word
                else f"Whether {r.data['change_ref']} applies to {target} is unknown"
            )
        details = [c["detail"] for c in r.data.get("checks", ())]
        summaries.append(
            summary[0].upper() + summary[1:] + (f" ({'; '.join(details)})" if details else "") + "."
        )
        for s in r.data.get("statements", ()):
            findings.append(
                Finding(text=f"{s['document']}: {s['says']}.", evidence_ids=s["evidence_ids"][:20])
            )
        if not r.data.get("statements") and r.envelope["evidence_refs"]:
            findings.append(Finding(text=summaries[-1][:800], evidence_ids=r.envelope["evidence_refs"][:20]))
        missing += r.data.get("missing", ())
    for code in unsettled:
        summaries.append(
            f"The question mentions {code}. If that is a revision, this does not say that it fits."
        )
        missing.append(f"Which revision is meant. If it is {code}, write: Revision {code}")
    unique = {f.text: f for f in findings}
    return SubmittedAnswer(
        kind="DECISION",
        status=status,
        summary=" ".join(dict.fromkeys(summaries))[:1500],
        findings=list(unique.values())[:15],
        missing_information=list(dict.fromkeys(missing))[:10],
        recommended_next_action="Supply the missing information." if missing else "None.",
    )
