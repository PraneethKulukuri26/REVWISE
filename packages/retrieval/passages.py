"""Split a document into passages that make sense on their own: a paragraph, a step or a table row."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from packages.extraction.extractors import PART, SERIAL, in_table, paragraphs
from packages.extraction.model import Page
from packages.extraction.parsers import locate

_IDENTIFIER = re.compile(rf"{PART}|{SERIAL}|\bECN-\d+\b|\bSP-\d+\b")
# A revision code is short: "B", "02", "A1" or "AB". A single small letter also counts, as people type it, but
# a small word does not: "SEAL-204 revision fits" names no revision.
_PART_REVISION = re.compile(rf"(?i:({PART}) revision) ([A-Z]{{1,2}}\d{{0,2}}|\d{{1,3}}|[a-z]\d{{0,2}})(?!\w)")
_PROCEDURE = re.compile(r"Procedure (SP-\d+)\.")


@dataclass(frozen=True)
class Passage:
    page: int
    locator: dict[str, Any]
    quote: str
    search_text: str
    identifiers: tuple[str, ...]
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class SourceClaim:
    id: str
    page: int
    locator: dict[str, Any]
    quote: str
    fields: dict[str, Any]  # what a table row says, by column


def identifiers(text: str) -> tuple[str, ...]:
    """Exact names in a text. A part with its revision counts as a name of its own."""
    pairs = [f"{part} REVISION {code}".upper() for part, code in _PART_REVISION.findall(text)]
    return tuple(dict.fromkeys(_IDENTIFIER.findall(text.upper()) + pairs))


def _stated_revisions(claims: Iterable[SourceClaim]) -> list[str]:
    """Part revisions that a table splits into columns, or a sentence into separate mentions."""
    return [
        f"{part} REVISION {claim.fields[name]}".upper()
        for claim in claims
        if (part := claim.fields.get("Part") or claim.fields.get("part"))
        for name in ("revision", "child_revision", "previous_revision", "supersedes_revision")
        if name in claim.fields
    ]


def _names(text: str, claims: Iterable[SourceClaim]) -> tuple[str, ...]:
    return tuple(dict.fromkeys([*identifiers(text), *_stated_revisions(claims)]))


def build_passages(pages: list[Page], claims: Iterable[SourceClaim], title: str) -> list[Passage]:
    by_page: dict[int, list[SourceClaim]] = {}
    for claim in claims:
        by_page.setdefault(claim.page, []).append(claim)
    if any(p.rows for p in pages):
        return [_row(claim, title) for p in pages for claim in by_page.get(p.number, [])]
    return [
        _text(page, quote, context, by_page.get(page.number, []))
        for page, quote, context in [*_table_rows(pages, title), *_paragraphs(pages, title)]
    ]


def _row(claim: SourceClaim, title: str) -> Passage:
    says = "; ".join(f"{name.replace('_', ' ')}: {value}" for name, value in claim.fields.items())
    text = f"{title}. {says}"
    return Passage(claim.page, claim.locator, claim.quote, text, _names(text, [claim]), (claim.id,))


def _text(page: Page, quote: str, context: str, claims: list[SourceClaim]) -> Passage:
    locator: dict[str, Any] = {"page": page.number}
    if boxes := locate(page, quote):
        locator["boxes"] = boxes
    own = [c for c in claims if c.quote in quote]
    return Passage(page.number, locator, quote, context, _names(context, own), tuple(c.id for c in own))


def _table_rows(pages: list[Page], title: str) -> Iterable[tuple[Page, str, str]]:
    for page in pages:
        for table in page.tables:
            header = table[0]
            for row in table[1:]:
                quote = " ".join(cell for cell in row if cell)
                if not quote:
                    continue
                named = "; ".join(f"{name}: {cell}" for name, cell in zip(header, row, strict=False) if cell)
                yield page, quote, f"{title}. {quote if len(row) == 2 else named}"


def _paragraphs(pages: list[Page], title: str) -> Iterable[tuple[Page, str, str]]:
    by_number, heading, procedure = {p.number: p for p in pages}, "", ""
    for number, is_heading, text in paragraphs(pages):
        if is_heading:
            heading, procedure = re.sub(r"^\d+\. ", "", text), ""
            continue
        if in_table(pages, number, text):
            continue
        if m := _PROCEDURE.match(text):
            procedure = m[1]
        context = ". ".join(filter(None, [title, heading, procedure and f"Procedure {procedure}", text]))
        yield by_number[number], text, context
