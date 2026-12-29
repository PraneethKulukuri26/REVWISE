"""Find claims with fixed patterns.

The patterns cover the document layouts in docs/data-dictionary.md. Anything that looks relevant but does
not match is reported as a finding, never skipped in silence.
"""

import re
from collections.abc import Iterator
from datetime import date
from pathlib import PurePath
from typing import Any

from packages.contracts.enums import (
    DocumentType,
    ExtractionMethod,
    LifecycleStatus,
    PartRelation,
    VersionStatus,
)
from packages.extraction.model import (
    DOUBTFUL,
    RECOGNISED,
    REVIEW_BELOW,
    ClaimDraft,
    Declared,
    Extraction,
    Finding,
    Line,
    Page,
    Severity,
)
from packages.extraction.parsers import locate

PART = r"(?<![\w-])[A-Z]{3,4}-\d{3}(?![\w-])"
SERIAL = r"(?<![\w-])[A-Z]+\d*-\d{4,}(?![\w-])"
DATE = r"\d{4}-\d\d-\d\d"

_MENTION = re.compile(rf"(?P<part>{PART})(?: Revision (?P<revision>\w+))?")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def extract(filename: str, pages: list[Page], declared: Declared | None = None) -> Extraction:
    result, declared = Extraction(), declared or Declared()
    kinds = _classify(pages)
    meta = result.metadata
    if declared.document_type:
        meta.document_type, meta.type_confidence = declared.document_type, 1.0
    elif len(kinds) == 1:
        meta.document_type, meta.type_confidence = kinds[0], 0.95
    else:
        found = f"It could be: {', '.join(kinds)}." if kinds else "No known layout matched."
        result.findings.append(Finding("TYPE_UNCERTAIN", f"The document type is unclear. {found}"))
        return result

    if meta.document_type is DocumentType.ENGINEERING_CHANGE_NOTICE:
        _change_notice(pages, result)
    elif meta.document_type is DocumentType.SERVICE_MANUAL:
        _service_manual(pages, result)
    else:
        _spreadsheet(filename, pages, result)
    if not result.claims:
        result.findings.append(Finding("NO_CLAIMS", "No facts could be extracted from this document."))
    _apply_declared(result, declared)
    _attach_locations(pages, result)
    _misread_names(pages, result)
    return result


def _apply_declared(result: Extraction, declared: Declared) -> None:
    """Fill gaps with what the uploader stated. Where the document says otherwise, the document wins."""
    meta = result.metadata
    from_filename = meta.document_type not in (
        DocumentType.ENGINEERING_CHANGE_NOTICE,
        DocumentType.SERVICE_MANUAL,
    )
    for name in ("document_ref", "version_label", "product_family", "issued_at", "effective_at"):
        stated, found = getattr(declared, name), getattr(meta, name)
        if stated is None or stated == found:
            continue
        # A CSV has no title, so its name and version were only guessed from the file name.
        guessed = from_filename and name in ("document_ref", "version_label") and meta.issued_at is None
        # Change notices carry no issue number, so "Issue 1" is only an assumption.
        guessed |= meta.document_type is DocumentType.ENGINEERING_CHANGE_NOTICE and name == "version_label"
        if found is None or guessed:
            setattr(meta, name, stated)
        else:
            message = f"You gave {name} as {stated}, but the document says {found}. The document was used."
            result.findings.append(Finding("DETAILS_DISAGREE", message))
    meta.title = meta.title if meta.title and not from_filename else meta.document_ref
    if meta.version_label is None:
        result.findings.append(Finding("VERSION_MISSING", "The document does not state its version."))
    if meta.issued_at is None and meta.status is not VersionStatus.DRAFT:
        result.findings.append(Finding("ISSUE_DATE_MISSING", "The issue date is unknown."))


def mentions(claim: ClaimDraft) -> set[tuple[str, str | None]]:
    """Parts, and revisions where stated, that a claim refers to."""
    o, found = claim.object, set()
    if claim.subject_type == "PART":
        for key in ("revision", "previous_revision", "child_revision", "supersedes_revision"):
            if key in o:
                found.add((claim.subject_key, o[key]))
        if "parent_part" in o:
            found.add((o["parent_part"], o.get("parent_revision")))
    elif claim.predicate == "HAS_STEP":
        found |= {(m["part"], m["revision"]) for m in _MENTION.finditer(o["text"])}
    return found


def _classify(pages: list[Page]) -> list[DocumentType]:
    if any(p.rows for p in pages):
        return list(dict.fromkeys(kind for p in pages for kind in _find_header(p)[0]))
    title = " ".join(x.text for x in pages[0].lines if not x.furniture and x.size >= 1.5 * _body_size(pages))
    kinds = []
    if re.search(r"Engineering Change Notice", title, re.IGNORECASE):
        kinds.append(DocumentType.ENGINEERING_CHANGE_NOTICE)
    if re.search(r"Service Manual", title, re.IGNORECASE):
        kinds.append(DocumentType.SERVICE_MANUAL)
    return kinds


def _misread_names(pages: list[Page], result: Extraction) -> None:
    """In a scan, SEAL-2O4 is probably SEAL-204. It matches no pattern, so it would be skipped in silence."""
    for page in (p for p in pages if p.recognised):
        names = {w.strip(".,;:()'\"") for w in page.text.split()}
        unknown = sorted(
            n for n in names
            if re.fullmatch(r"[A-Z0-9]{2,6}-(?=\w*\d)[A-Za-z0-9]{3,6}", n)
            and not re.fullmatch(rf"{PART}|{SERIAL}|ECN-\d+|SP-\d+|\d+-\d+", n)
        )  # fmt: skip
        if unknown:
            message = f"These look like misread part numbers or serials: {', '.join(unknown[:10])}."
            result.findings.append(Finding("NAME_UNCLEAR", message, page=page.number))


def _touch(a: list[float], b: list[float]) -> bool:
    width, height = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return width > 0 and height > 0.5 * min(a[3] - a[1], b[3] - b[1])


def _attach_locations(pages: list[Page], result: Extraction) -> None:
    """Drop any claim whose quote cannot be found where it is supposed to be."""
    by_number = {p.number: p for p in pages}
    kept = []
    for claim in result.claims:
        page = by_number[claim.page]
        if page.rows:
            kept.append(claim)
        elif boxes := locate(page, claim.quote):
            claim.locator["boxes"] = boxes
            kept.append(claim)
        else:
            message = f"A claim about {claim.subject_key} was dropped because its quote was not found."
            result.findings.append(Finding("QUOTE_NOT_FOUND", message, page=claim.page))
        if claim.confidence < REVIEW_BELOW:
            message = f"{claim.predicate} for {claim.subject_key} needs checking against the source."
            result.findings.append(Finding("LOW_CONFIDENCE", message, page=claim.page))
        if page.recognised:
            disputed = page.doubtful & set(claim.quote.split())
            claim.confidence = min(claim.confidence, DOUBTFUL if disputed else RECOGNISED)
            claim.method = ExtractionMethod.RECOGNISED
            changed = [p["at"] for p in page.pieces if "was" in p]
            if any(_touch(a, b) for a in claim.locator.get("boxes", ()) for b in changed):
                claim.locator["corrected"] = True
    result.claims = kept


# --- PDF helpers ----------------------------------------------------------------------------------


def _body_size(pages: list[Page]) -> float:
    sizes: dict[float, int] = {}
    for line in (x for p in pages for x in p.lines if not x.furniture):
        sizes[line.size] = sizes.get(line.size, 0) + len(line.text)
    return max(sizes, key=sizes.get, default=10.0)


def paragraphs(pages: list[Page]) -> Iterator[tuple[int, bool, str]]:
    """(page, is heading, text), joining wrapped lines by their spacing."""
    heading_size = 1.15 * _body_size(pages)
    for page in pages:
        current: list[Line] = []
        for line in (x for x in page.lines if not x.furniture):
            if current:
                last = current[-1]
                wrapped = line.size == last.size and -1 <= line.bbox[1] - last.bbox[3] <= 0.4 * line.size
                if not wrapped:
                    yield page.number, last.size >= heading_size, " ".join(x.text for x in current)
                    current = []
            current.append(line)
        if current:
            yield page.number, current[-1].size >= heading_size, " ".join(x.text for x in current)


def _cover_fields(pages: list[Page]) -> dict[str, tuple[int, str, str]]:
    """Two-column tables as {lower-case name: (page, value, quote)}."""
    fields: dict[str, tuple[int, str, str]] = {}
    for page in pages:
        for table in page.tables:
            for row in table:
                if len(row) == 2 and row[0] and row[1]:
                    fields.setdefault(row[0].lower(), (page.number, row[1], f"{row[0]} {row[1]}"))
    return fields


def _day(text: str) -> date | None:
    match = re.match(rf"({DATE})\b", text)
    try:
        return date.fromisoformat(match[1]) if match else None
    except ValueError:
        return None


def _claim(result: Extraction, page: int, quote: str, subject: tuple[str, str], predicate: str,
           obj: dict[str, Any], confidence: float = 0.95, **locator: Any) -> None:  # fmt: skip
    result.claims.append(
        ClaimDraft(
            page,
            {"page": page, **locator},
            quote,
            *subject,
            predicate,
            obj,
            confidence,
            ExtractionMethod.PATTERN,
        )  # fmt: skip
    )


def _serials(text: str) -> dict[str, str] | None:
    """Read "X onward" or "X to Y". Returns None if the wording is not understood."""
    if match := re.fullmatch(rf"({SERIAL}) onward", text):
        return {"serial_from": match[1]}
    if match := re.fullmatch(rf"({SERIAL}) to ({SERIAL})(?: inclusive)?", text):
        return {"serial_from": match[1], "serial_to": match[2]}
    return None


# --- engineering change notices -------------------------------------------------------------------

_RANGE = rf"(?P<serials>{SERIAL} onward|{SERIAL} to {SERIAL}(?: inclusive)?)"
_SUPERSEDES = re.compile(
    rf"(?P<part>{PART}) Revision (?P<new>\w+) supersedes Revision (?P<old>\w+) for machines {_RANGE}\."
)
_PROHIBITS = re.compile(
    rf"(?:From the effective date, )?[Dd]o not install (?P<part>{PART}) Revision (?P<rev>\w+)"
    rf" on machines {_RANGE}\."
)
_RETAINS = re.compile(
    rf"Machines (?P<last>{SERIAL}) and earlier continue to use (?P<part>{PART}) Revision (?P<rev>\w+)\."
)
_EXCLUDES = re.compile(rf"Machines (?P<first>{SERIAL}) to (?P<last>{SERIAL}) are excluded\b.*")
# A cancelled notice is still a released document; the rules check the notice's own status.
_NOTICE_STATUS = {
    "APPROVED": VersionStatus.RELEASED,
    "REJECTED": VersionStatus.RELEASED,
    "CANCELLED": VersionStatus.RELEASED,
    "WITHDRAWN": VersionStatus.RELEASED,
    "DRAFT": VersionStatus.DRAFT,
}


def _change_notice(pages: list[Page], result: Extraction) -> None:
    meta, fields = result.metadata, _cover_fields(pages)
    match = re.search(r"ECN-\d+", pages[0].text)
    ref = match[0] if match else None
    if ref is None:
        result.findings.append(Finding("FIELD_MISSING", "The change notice number was not found.", page=1))
        return
    meta.document_ref, meta.version_label = ref, "Issue 1"
    meta.title = f"{ref} {fields['title'][1]}" if "title" in fields else ref
    subject = ("CHANGE_NOTICE", ref)

    for name in ("status", "issued date", "effective date", "product family"):
        if name not in fields:
            result.findings.append(Finding("FIELD_MISSING", f"The {name} was not found.", page=1))
    if "status" in fields:
        page, value, quote = fields["status"]
        meta.status = _NOTICE_STATUS.get(value.upper())
        _claim(result, page, quote, subject, "HAS_STATUS", {"status": value.upper()})
        if meta.status is None:
            result.findings.append(
                Finding("STATUS_UNKNOWN", f"Status {value!r} is not recognised.", page=page)
            )
    if "product family" in fields:
        meta.product_family = fields["product family"][1].split()[0]
    if "issued date" in fields:
        meta.issued_at = _day(fields["issued date"][1])
    if "effective date" in fields:
        page, value, quote = fields["effective date"]
        meta.effective_at = _day(value)
        if meta.effective_at:
            _claim(result, page, quote, subject, "EFFECTIVE_FROM", {"effective_date": value})
        else:
            message = f"The effective date {value!r} is not a valid date."
            result.findings.append(Finding("FIELD_UNREADABLE", message, page=page))

    in_table = _notice_items(pages, result)
    in_text = _applicability_section(pages, result, subject)
    _reconcile_readings(result, in_table, in_text)


_Reading = tuple[int, str, dict[str, str]]  # page, quote, object


def _notice_items(pages: list[Page], result: Extraction) -> dict[str, _Reading]:
    readings: dict[str, _Reading] = {}
    wanted = ("part", "previous revision", "new revision", "serial range")
    for page in pages:
        for table in page.tables:
            header = [cell.lower() for cell in table[0]]
            if not set(wanted) <= set(header):
                if len(set(wanted) & set(header)) >= 2:
                    message = f"A table looks like the item table but has other columns: {', '.join(header)}."
                    result.findings.append(Finding("TABLE_NOT_READ", message, page=page.number))
                continue
            for row in table[1:]:
                part, old, new, text = (row[header.index(name)] for name in wanted)
                serials = _serials(text)
                if serials is None:
                    message = f"The serial range {text!r} for {part} could not be read."
                    result.findings.append(Finding("SERIALS_UNREADABLE", message, page=page.number))
                    continue
                quote = " ".join(cell for cell in row if cell)
                if part in readings:
                    message = f"{part} is listed more than once; only its first row was used."
                    result.findings.append(Finding("DUPLICATE_ROW", message, page=page.number))
                    continue
                readings[part] = (page.number, quote, {"revision": new, "previous_revision": old, **serials})
    return readings


def _applicability_section(
    pages: list[Page], result: Extraction, subject: tuple[str, str]
) -> dict[str, _Reading]:
    readings: dict[str, _Reading] = {}
    inside = found = False
    for page, heading, text in paragraphs(pages):
        if heading:
            inside = "applicability" in text.lower()
            found |= inside
            continue
        if not inside:
            continue
        for sentence in _SENTENCE_END.split(text):
            if m := _SUPERSEDES.fullmatch(sentence):
                obj = {"revision": m["new"], "previous_revision": m["old"], **_serials(m["serials"])}
                readings.setdefault(m["part"], (page, sentence, obj))
            elif m := _PROHIBITS.fullmatch(sentence):
                obj = {"revision": m["rev"], **_serials(m["serials"])}
                _claim(result, page, sentence, ("PART", m["part"]), "PROHIBITS_REVISION", obj)
            elif m := _RETAINS.fullmatch(sentence):
                obj = {"revision": m["rev"], "serial_to": m["last"]}
                _claim(result, page, sentence, ("PART", m["part"]), "RETAINS_REVISION", obj)
            elif m := _EXCLUDES.fullmatch(sentence):
                obj = {"serial_from": m["first"], "serial_to": m["last"]}
                _claim(result, page, sentence, subject, "EXCLUDES_SERIALS", obj)
            else:
                message = f"An applicability statement was not understood: {sentence[:200]!r}"
                result.findings.append(Finding("STATEMENT_NOT_READ", message, page=page))
    if not found:  # it may state exclusions, which appear nowhere else
        message = "No section about applicability was found."
        result.findings.append(Finding("SECTION_MISSING", message))
    return readings


def _reconcile_readings(
    result: Extraction, in_table: dict[str, _Reading], in_text: dict[str, _Reading]
) -> None:
    """The item table and the applicability text state the same fact twice; use one to check the other."""
    for part in dict.fromkeys([*in_table, *in_text]):
        both = [r[part] for r in (in_text, in_table) if part in r]
        if len(both) == 2 and both[0][2] == both[1][2]:
            both, confidence = both[:1], 0.99
        elif len(both) == 2:
            confidence = 0.5
            message = f"The item table and the applicability text disagree about {part}."
            result.findings.append(Finding("READINGS_DISAGREE", message, page=both[0][0]))
        else:
            confidence = 0.7  # nothing to check it against
        for page, quote, obj in both:
            _claim(result, page, quote, ("PART", part), "SUPERSEDES_REVISION", obj, confidence)


# --- service manuals ------------------------------------------------------------------------------

_STEP = re.compile(r"Step (?P<number>\d+)\. (?P<text>.+)")
_PROCEDURE = re.compile(r"Procedure (?P<ref>SP-\d+)\.(?: (?P<rest>.*))?")


def _service_manual(pages: list[Page], result: Extraction) -> None:
    meta, fields = result.metadata, _cover_fields(pages)
    family = fields["product family"][1].split()[0] if "product family" in fields else None
    revision = fields["manual revision"][1] if "manual revision" in fields else None
    for name in ("product family", "manual revision", "status"):
        if name not in fields:
            result.findings.append(Finding("FIELD_MISSING", f"The {name} was not found.", page=1))
    meta.product_family = family
    meta.document_ref = meta.title = f"{family} Service Manual" if family else None
    if "status" in fields:
        page, value, quote = fields["status"]
        word = value.split()[0].upper()
        meta.status = VersionStatus(word) if word in VersionStatus.__members__ else None
        if meta.status is None:
            result.findings.append(
                Finding("STATUS_UNKNOWN", f"Status {value!r} is not recognised.", page=page)
            )
        elif family and revision:
            key = ("DOCUMENT", f"{meta.document_ref} {revision}")
            _claim(result, page, quote, key, "HAS_STATUS", {"status": meta.status.value})
    if revision:
        meta.version_label = f"{revision} draft" if meta.status is VersionStatus.DRAFT else revision
    if "issued date" in fields:
        meta.issued_at = _day(fields["issued date"][1])

    ref, expected, seen, title = None, 1, set(), None
    previous: tuple[int, str] | None = None  # the step before this paragraph
    scanned = {p.number for p in pages if p.recognised}
    for page, heading, text in paragraphs(pages):
        if heading:
            if _STEP.match(text) or _PROCEDURE.match(text):
                message = f"This looks like a heading and was not read as a step: {text[:200]!r}"
                result.findings.append(Finding("STATEMENT_NOT_READ", message, page=page))
            ref, previous, title = None, None, (page, text)
            continue
        if m := _PROCEDURE.fullmatch(text):
            ref, expected = m["ref"], 1
            if ref in seen:
                message = f"Procedure {ref} appears more than once."
                result.findings.append(Finding("DUPLICATE_PROCEDURE", message, page=page))
            seen.add(ref)
            if title:
                name = {"title": re.sub(r"^\d+\. ", "", title[1])}
                _claim(result, title[0], title[1], ("PROCEDURE", ref), "HAS_TITLE", name)
            _scope(result, page, ref, m["rest"] or "")
        elif m := _STEP.fullmatch(text):
            number = int(m["number"])
            if ref is None:
                message = f"Step {number} does not belong to a numbered procedure."
                result.findings.append(Finding("STEP_WITHOUT_PROCEDURE", message, page=page))
                continue
            if number != expected:
                message = f"{ref} goes from step {expected - 1} to step {number}."
                result.findings.append(Finding("STEP_MISSING", message, page=page))
            expected = number + 1
            obj = {"step_no": number, "text": m["text"]}
            _claim(result, page, m["text"], ("PROCEDURE", ref), "HAS_STEP", obj, procedure=ref, step=number)
            _step_parts(result, page, ref, number, m["text"])
            previous = (page, m["text"])
            continue
        elif previous and page > previous[0] and not previous[1].endswith((".", "!", "?")):
            message = f"A step of {ref} continues from page {previous[0]}; only its first part was read."
            result.findings.append(Finding("STEP_CUT_OFF", message, page=page))
        elif page in scanned and ref and not in_table(pages, page, text):  # perhaps a misread "Step"
            message = f"Text in {ref} was not read as a step: {text[:200]!r}"
            result.findings.append(Finding("STATEMENT_NOT_READ", message, page=page))
        elif re.search(rf"{PART}|{SERIAL}", text) and not in_table(pages, page, text):
            message = f"Text outside the numbered steps was not read: {text[:200]!r}"
            result.findings.append(Finding("STATEMENT_NOT_READ", message, Severity.INFO, page))
        previous = None


_FITS = r"(?:install|fit|refit|insert|mount)"
_TAKES_OUT = r"(?:remove|withdraw|detach|extract)"
_VERB = re.compile(rf"\b(?:(?P<fits>{_FITS})|(?P<out>{_TAKES_OUT}))\b", re.IGNORECASE)
_INDIRECT = re.compile(
    r"\b(?:above|below|near|behind|beside|from|on|onto|into|of|to|with|under|over|for|until|using)\b"
)
_UNCLEAR = re.compile(r"\b(?:not|never|instead|unless|if|or|except|only|alternatively)\b", re.IGNORECASE)
_NUMBERS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
_COUNT = re.compile(r"\s*(?:(?:the|all)\s+)?(\w+)\s+(?:(?:old|new|used|worn)\s+)?")
_FITTED_FROM = re.compile(rf"(?P<part>{PART}) is fitted from machine (?P<serial>{SERIAL}) onward\.?")


def _step_parts(result: Extraction, page: int, ref: str, step: int, text: str) -> None:
    """Record what a step does with each part it names."""
    found: dict[tuple[str, str | None], dict[str, Any]] = {}
    unclear = set()
    for sentence in _SENTENCE_END.split(text):
        if m := _FITTED_FROM.fullmatch(sentence):
            same = [obj for (part, _), obj in found.items() if part == m["part"]]
            for obj in same:
                obj["serial_from"] = m["serial"]
            if same:
                continue
        for m in _MENTION.finditer(sentence):
            before, after = sentence[: m.start()], sentence[m.end() :]
            verbs = list(_VERB.finditer(before))
            between = before[verbs[-1].end() :] if verbs else ""
            relation = PartRelation.REFERENCES
            if verbs and not _INDIRECT.search(between):
                relation = PartRelation.INSTALLS if verbs[-1]["fits"] else PartRelation.REMOVES
            obj: dict[str, Any] = {"step_no": step, "part": m["part"], "relation": relation.value}
            if m["revision"]:
                obj["revision"] = m["revision"]
            if relation is not PartRelation.REFERENCES:
                count = _COUNT.fullmatch(between)
                word = count[1].lower() if count else ""
                number = int(word) if word.isdigit() else _NUMBERS.get(word)
                if number:
                    obj["quantity"] = number
            limits = re.match(r" on machines (.+?)\.?$", after)
            if limits and (serials := _serials(limits[1])) and "serial_to" not in serials:
                obj |= serials
            elif re.search(SERIAL, sentence):
                unclear.add(m["part"])
            if _UNCLEAR.search(sentence):
                unclear.add(m["part"])
            found.setdefault((m["part"], m["revision"]), obj)
    for (part, _), obj in found.items():
        if part in unclear:
            message = f"{ref} step {step}: it is not clear when {part} is to be used: {text[:200]!r}"
            result.findings.append(Finding("PART_USE_UNCLEAR", message, page=page))
            obj = {"step_no": step, "part": part, "relation": PartRelation.REFERENCES.value}
        _claim(result, page, text, ("PROCEDURE", ref), "USES_PART", obj, 0.85, procedure=ref, step=step)


def in_table(pages: list[Page], number: int, text: str) -> bool:
    page = next(p for p in pages if p.number == number)
    return any(text in cell for table in page.tables for row in table for cell in row)


def _scope(result: Extraction, page: int, ref: str, rest: str) -> None:
    for sentence in _SENTENCE_END.split(rest):
        if not sentence.startswith("Applies to"):
            continue
        if m := re.fullmatch(r"Applies to all (\S+) machines\.", sentence):
            obj = {"product_family": m[1]}
        elif (m := re.fullmatch(r"Applies to machines (.+)\.", sentence)) and _serials(m[1]):
            obj = _serials(m[1])
        else:
            message = f"The scope of {ref} was not understood: {sentence[:200]!r}"
            result.findings.append(Finding("STATEMENT_NOT_READ", message, page=page))
            continue
        before = rest[: rest.index(sentence)]
        _claim(result, page, f"Procedure {ref}. {before}{sentence}", ("PROCEDURE", ref), "APPLIES_TO", obj)


# --- spreadsheets ---------------------------------------------------------------------------------

_ALIASES = {
    "part": "part_number", "part_no": "part_number", "part_num": "part_number", "item_number": "part_number",
    "rev": "revision", "qty": "quantity", "status": "lifecycle_status", "lifecycle": "lifecycle_status",
    "parent": "parent_part", "child": "child_part", "component": "child_part",
    "parent_rev": "parent_revision",
    "child_rev": "child_revision", "component_revision": "child_revision", "serial": "machine_serial",
    "serial_number": "machine_serial", "from_serial": "serial_from", "to_serial": "serial_to",
    "built": "build_date", "family": "product_family",
}  # fmt: skip
# type: (columns that identify it, subject type, subject column, predicate)
_LAYOUTS = {
    DocumentType.BOM_EXPORT: (
        {"parent_part", "parent_revision", "child_part", "child_revision", "quantity"},
        "PART", "child_part", "BOM_LISTS_REVISION",
    ),
    DocumentType.PART_MASTER: (
        {"part_number", "revision", "lifecycle_status"}, "PART", "part_number", "HAS_REVISION",
    ),
    DocumentType.PARTS_CATALOG: (
        {"part_number", "revision", "quantity", "serial_from"},
        "PART", "part_number", "CATALOG_LISTS_REVISION",
    ),
    DocumentType.MACHINE_REGISTER: (
        {"machine_serial", "product_family", "build_date"}, "MACHINE", "machine_serial", "REGISTERED_AS",
    ),
}  # fmt: skip
_KNOWN_COLUMNS = {
    "part_number", "description", "revision", "lifecycle_status", "valid_from", "valid_to",
    "supersedes_revision", "parent_part", "parent_revision", "item_ref", "child_part", "child_revision",
    "quantity", "serial_from", "serial_to", "machine_serial", "product_family", "build_date", "site",
}  # fmt: skip
_CHECKS = {
    "part_number": PART, "parent_part": PART, "child_part": PART,
    "serial_from": SERIAL, "serial_to": SERIAL, "machine_serial": SERIAL,
    "quantity": r"[1-9]\d*", "item_ref": r"\d+",
    "lifecycle_status": "|".join(LifecycleStatus),
}  # fmt: skip


def _column(name: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return _ALIASES.get(key, key)


def _find_header(page: Page) -> tuple[list[DocumentType], int, list[str]]:
    """Every layout whose columns are present in the first matching row."""
    for index, (_, cells) in enumerate(page.rows[:20]):
        columns = [_column(cell) for cell in cells]
        kinds = [kind for kind, (required, *_) in _LAYOUTS.items() if required <= set(columns)]
        if kinds:
            return kinds, index, columns
    return [], 0, []


def _spreadsheet(filename: str, pages: list[Page], result: Extraction) -> None:
    meta, kind = result.metadata, result.metadata.document_type
    stem = PurePath(filename).stem
    dated = re.search(r"[-_ ]?(\d{4}-\d{2})$", stem)
    meta.document_ref = stem[: dated.start()] if dated else stem
    meta.version_label = dated[1] if dated else None
    meta.status = VersionStatus.RELEASED

    for page in pages:
        found, index, columns = _find_header(page)
        if kind not in found:
            if page.rows:
                message = f"Sheet {page.sheet_name or page.number} does not have the expected columns."
                result.findings.append(Finding("SHEET_NOT_READ", message, page=page.number))
            continue
        for _, cells in page.rows[:index]:
            title = re.match(rf"(?P<ref>.+?) (?P<label>Revision \w+)(?: - issued (?P<day>{DATE}))?$",
                             " ".join(filter(None, cells)))  # fmt: skip
            if title:
                meta.document_ref, meta.version_label = title["ref"], title["label"]
                meta.issued_at = _day(title["day"] or "")
        _rows(page, index, columns, result)


def _rows(page: Page, index: int, columns: list[str], result: Extraction) -> None:
    required, subject_type, subject, predicate = _LAYOUTS[result.metadata.document_type]
    repeated = {c for c in columns if c in _KNOWN_COLUMNS and columns.count(c) > 1}
    if repeated:
        message = f"More than one column could be {', '.join(sorted(repeated))}, so no rows were read."
        result.findings.append(Finding("COLUMNS_AMBIGUOUS", message, page=page.number))
        return
    ignored = [c for c in columns if c and c not in _KNOWN_COLUMNS]
    if ignored:
        message = f"Columns not used: {', '.join(ignored)}."
        result.findings.append(Finding("COLUMNS_IGNORED", message, Severity.INFO, page.number))

    seen = set()
    for number, cells in page.rows[index + 1 :]:
        row = {c: v for c, v in zip(columns, cells, strict=False) if c in _KNOWN_COLUMNS and v}
        problems = [f"{c} is missing" for c in sorted(required - row.keys())]
        problems += [
            f"{c} {row[c]!r} is not valid"
            for c, pattern in _CHECKS.items()
            if c in row and not re.fullmatch(pattern, row[c], re.ASCII)
        ]
        problems += [
            f"{c} {row[c]!r} is not a date"
            for c in ("valid_from", "valid_to", "build_date")
            if c in row and _day(row[c]) is None
        ]
        key = tuple(row.get(c) for c in (subject, "revision", "parent_part", "serial_from", "item_ref"))
        if key in seen:
            problems.append("it repeats an earlier row")
        seen.add(key)
        if problems:
            message = f"Row {number} was not read: {'; '.join(problems)}."
            result.findings.append(Finding("ROW_NOT_READ", message, page=page.number))
            continue
        locator = {"row": number} | ({"sheet": page.sheet_name} if page.sheet_name else {})
        obj = {c: int(v) if c in ("quantity", "item_ref") else v for c, v in row.items() if c != subject}
        result.claims.append(
            ClaimDraft(
                page.number,
                locator,
                " | ".join(cells),
                subject_type,
                row[subject],
                predicate,
                obj,
                1.0,
                ExtractionMethod.TABULAR,
            )  # fmt: skip
        )
