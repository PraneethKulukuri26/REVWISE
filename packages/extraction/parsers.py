"""Check uploaded files and read them into pages. Every file is treated as untrusted."""

import csv
import io
import re
import time
import zipfile
from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import date, datetime
from pathlib import PurePath
from typing import Any

import pymupdf
from openpyxl import load_workbook

from packages.extraction.model import FileRejected, Finding, Line, Page, Severity
from packages.extraction.ocr import Recognised, even_out, looks_scanned, recognise

MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
MAX_PAGES = 300
MAX_ROWS = 50_000
MAX_COLUMNS = 100
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MIN_PAGE_CHARACTERS = 25
MAX_SCANNED_PAGES, MAX_SCAN_SECONDS = 40, 300  # a page takes two to four seconds
LEAST_DPI, GOOD_DPI = 140, 200  # in a test, more than half the facts were lost at 100 and none at 150

_ACTIVE_PDF = re.compile(r"/(JavaScript|JS|Launch|EmbeddedFile|RichMedia|XFA)\b")


def check_file(filename: str, data: bytes) -> str:
    """Cheap checks made before a file is stored. Returns the file extension."""
    extension = PurePath(filename).suffix.lower()
    if extension not in MEDIA_TYPES:
        raise FileRejected("UNSUPPORTED_TYPE", "Only PDF, CSV and XLSX files are supported.")
    if not data:
        raise FileRejected("EMPTY_FILE", "The file is empty.")
    matches = {
        ".pdf": data.startswith(b"%PDF-"),
        ".xlsx": data.startswith(b"PK\x03\x04"),
        ".csv": b"\x00" not in data and not data.startswith((b"%PDF-", b"PK\x03\x04")),
    }
    if not matches[extension]:
        raise FileRejected("CONTENT_MISMATCH", f"The contents are not a valid {extension[1:].upper()} file.")
    return extension


def parse(
    filename: str, data: bytes, corrections: Sequence[dict[str, Any]] = ()
) -> tuple[list[Page], list[Finding]]:
    """`corrections` are changes a person made to the text of scanned pages."""
    extension = check_file(filename, data)
    if extension == ".pdf":
        return _parse_pdf(data, corrections)
    return (_parse_csv if extension == ".csv" else _parse_xlsx)(data)


def _clean(text: str) -> str:
    return " ".join(text.replace("\x00", "").split())


# --- PDF -------------------------------------------------------------------------------------------


def _parse_pdf(data: bytes, corrections: Sequence[dict[str, Any]]) -> tuple[list[Page], list[Finding]]:
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except Exception as error:
        raise FileRejected("UNREADABLE_FILE", "The PDF is damaged and cannot be opened.") from error
    with pdf:
        if pdf.needs_pass:
            raise FileRejected("PASSWORD_PROTECTED", "The PDF is password protected.")
        if not 0 < pdf.page_count <= MAX_PAGES:
            raise FileRejected("TOO_LARGE", f"PDFs may have at most {MAX_PAGES} pages.")
        if pdf.embfile_count() or any(
            _ACTIVE_PDF.search(pdf.xref_object(x)) for x in range(1, pdf.xref_length())
        ):
            raise FileRejected("ACTIVE_CONTENT", "The PDF contains scripts or embedded files.")

        findings, raw, scans, started = [], [], {}, time.monotonic()
        for number, page in enumerate(pdf, 1):
            characters = len("".join(page.get_text().split()))
            if looks_scanned(page, characters, MIN_PAGE_CHARACTERS):
                if len(scans) < MAX_SCANNED_PAGES and time.monotonic() - started < MAX_SCAN_SECONDS:
                    scan = scans[number] = recognise(page, [c for c in corrections if c["page"] == number])
                    findings += _doubts(number, scan)
                    text, size = " ".join(w[4] for w in scan.words), page.rect
                    raw.append((number, text, size.width, size.height, scan, tuple(scan.words),
                                tuple(tuple(map(tuple, table)) for table in scan.tables)))  # fmt: skip
                    continue
                message = (
                    f"At most {MAX_SCANNED_PAGES} scanned pages are read, for up to {MAX_SCAN_SECONDS // 60} "
                    "minutes. This one was not."
                )
                findings.append(Finding("PAGE_NOT_READ", message, page=number))
            lines = [
                Line(text, tuple(round(v, 1) for v in line["bbox"]), round(line["spans"][0]["size"], 1))
                for block in page.get_text("dict")["blocks"]
                for line in block.get("lines", [])
                if (text := _clean("".join(span["text"] for span in line["spans"])))
            ]
            words = tuple((*w[:4], w[4].replace("\x00", "")) for w in page.get_text("words"))
            text = " ".join(w[4] for w in words)
            drawings = page.get_drawings()
            # Only ruled tables are recognised, and the search is slow, so skip pages without any lines.
            tables = tuple(
                tuple(tuple(_clean(cell or "") for cell in row) for row in table.extract())
                for table in (page.find_tables().tables if drawings else ())
            )
            raw.append((number, text, page.rect.width, page.rect.height, lines, words, tables))

    if scans:
        even_out(scans.values())
        raw = [(*r[:4], scans[r[0]].lines, *r[5:]) if r[0] in scans else r for r in raw]
        pages_read = ", ".join(map(str, scans))
        message = (
            f"Scanned pages read by text recognition: {pages_read}. Compare every value with the page, "
            "because recognition can confuse or miss characters."
        )
        findings.insert(0, Finding("READ_FROM_SCAN", message, page=next(iter(scans))))
    lost = [c for scan in scans.values() for c in scan.lost] + [
        c for c in corrections if c["page"] not in scans
    ]
    for c in lost:
        message = f"The correction {c['text']!r} no longer fits what is read there. Make it again."
        findings.append(Finding("CORRECTION_LOST", message, page=c["page"]))
    if len(corrections) > len(lost):
        count = len(corrections) - len(lost)
        message = f"{count} {'line was' if count == 1 else 'lines were'} corrected by hand."
        findings.append(Finding("CORRECTED_BY_HAND", message, Severity.INFO))
    repeated = _repeated_lines(raw)
    pages = [
        Page(
            number,
            text,
            width=width,
            height=height,
            lines=tuple(
                Line(x.text, x.bbox, x.size, _in_margin(x, height) and _digitless(x.text) in repeated)
                for x in lines
            ),
            words=words,
            tables=tables,
            recognised=number in scans,
            doubtful=frozenset(
                w for used, other, _ in scans[number].differing for w in (used, *other.split())
            )
            if number in scans
            else frozenset(),
            pieces=tuple(scans[number].pieces) if number in scans else (),
        )
        for number, text, width, height, lines, words, tables in raw
    ]
    return pages, findings


def _doubts(number: int, scan: Recognised) -> list[Finding]:
    found = []
    if not scan.words:
        return [Finding("PAGE_NOT_READ", "The page looks scanned, but no text was found on it.", page=number)]
    if scan.dpi and scan.dpi < LEAST_DPI:
        message = (
            f"The scan has only about {scan.dpi} dots per inch, so characters are often confused. "
            f"Scan it again with at least {GOOD_DPI}."
        )
        found.append(Finding("LOW_RESOLUTION", message, page=number))
    if scan.differing:
        pairs = [f"{used or 'nothing'!r} or {other or 'nothing'!r}" for used, other, _ in scan.differing[:10]]
        more = f" and {len(scan.differing) - 10} more" if len(scan.differing) > 10 else ""
        message = f"Two readings of the page differ: {'; '.join(pairs)}{more}."
        found.append(Finding("READINGS_DIFFER", message, page=number))
    if scan.unread:
        places = "One place" if scan.unread == 1 else f"{scan.unread} places"
        message = f"{places} on the page could not be read. It may be a picture, a stamp or missed text."
        found.append(Finding("PART_NOT_READ", message, page=number))
    return found


def _digitless(text: str) -> str:
    """For comparing headers and footers: page numbers vary, and recognition loses dashes."""
    return " ".join(re.findall(r"#|[^\W_]+", re.sub(r"\d+", "#", text)))


def _in_margin(line: Line, height: float) -> bool:
    return line.bbox[3] < height * 0.08 or line.bbox[1] > height * 0.92


def _repeated_lines(raw: list[tuple]) -> set[str]:
    seen = Counter(
        text for _, _, _, height, lines, *_ in raw
        for text in {_digitless(x.text) for x in lines if _in_margin(x, height)}
    )  # fmt: skip
    return {text for text, count in seen.items() if count > 1 and count > len(raw) / 2}


def render_pages(data: bytes, dpi: int = 110, longest_side: int = 2000) -> Iterator[bytes]:
    """PNG images of all pages. The size limit stops an oversized page from exhausting memory."""
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        for page in pdf:
            scale = min(dpi / 72, longest_side / max(page.rect.width, page.rect.height, 1))
            yield page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")


def outline(png: bytes, page_width: float, boxes: list[list[float]]) -> bytes:
    """Draw a frame around each box, given in page coordinates, on a rendered page."""
    pixmap = pymupdf.Pixmap(png)
    scale, red = pixmap.width / page_width, (200, 30, 30)
    for x0, y0, x1, y1 in boxes:
        left, top, right, bottom = (int(v * scale) for v in (x0 - 3, y0 - 2, x1 + 3, y1 + 2))
        for edge in ((left, top, right, top + 3), (left, bottom - 3, right, bottom),
                     (left, top, left + 3, bottom), (right - 3, top, right, bottom)):  # fmt: skip
            pixmap.set_rect(pymupdf.IRect(edge) & pixmap.irect, red)
    return pixmap.tobytes("png")


def locate(page: Page, quote: str) -> list[list[float]] | None:
    """Boxes around a quote, one per line of text, or None if the quote is not on the page."""
    wanted, words = quote.split(), [w[4] for w in page.words]
    starts = [i for i in range(len(words) - len(wanted) + 1) if words[i : i + len(wanted)] == wanted]
    if not wanted or not starts:
        return None
    boxes: list[list[float]] = []
    for x0, y0, x1, y1, _ in page.words[starts[0] : starts[0] + len(wanted)]:
        if boxes and abs(boxes[-1][1] - y0) < 3:
            last = boxes[-1]
            boxes[-1] = [min(last[0], x0), min(last[1], y0), max(last[2], x1), max(last[3], y1)]
        else:
            boxes.append([x0, y0, x1, y1])
    return [[round(v, 1) for v in box] for box in boxes]


# --- spreadsheets ------------------------------------------------------------------------------------


def _sheet(number: int, name: str | None, rows: list[tuple[int, tuple[str, ...]]]) -> Page:
    return Page(number, "\n".join(" | ".join(cells) for _, cells in rows), sheet_name=name, rows=tuple(rows))


def _check_shape(rows: int, columns: int) -> None:
    if rows > MAX_ROWS or columns > MAX_COLUMNS:
        raise FileRejected("TOO_LARGE", f"Sheets may have at most {MAX_ROWS} rows and {MAX_COLUMNS} columns.")


def _parse_csv(data: bytes) -> tuple[list[Page], list[Finding]]:
    findings = []
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
        message = "The file is not UTF-8. It was read as Windows-1252, so check accented characters."
        findings.append(Finding("ENCODING_GUESSED", message, Severity.INFO))
    first_line = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=first_line.count)
    rows = []
    try:
        for number, cells in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter), 1):
            _check_shape(number, len(cells))
            if any(cell.strip() for cell in cells):
                rows.append((number, tuple(_clean(cell) for cell in cells)))
    except csv.Error as error:
        raise FileRejected("UNREADABLE_FILE", "The CSV file cannot be read.") from error
    return [_sheet(1, None, rows)], findings


def _parse_xlsx(data: bytes) -> tuple[list[Page], list[Finding]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
        if sum(e.file_size for e in entries) > MAX_UNPACKED_BYTES:
            raise FileRejected("TOO_LARGE", "The workbook is too large when unpacked.")
        if any("vbaproject" in e.filename.lower() or "/embeddings/" in e.filename.lower() for e in entries):
            raise FileRejected("ACTIVE_CONTENT", "The workbook contains macros or embedded files.")
        values = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        formulas = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    except FileRejected:
        raise
    except Exception as error:
        raise FileRejected("UNREADABLE_FILE", "The workbook is damaged and cannot be opened.") from error

    pages, findings = [], []
    try:
        for number, sheet in enumerate(values.worksheets, 1):
            rows, unread = [], []
            pairs = zip(sheet.iter_rows(), formulas[sheet.title].iter_rows(), strict=False)
            for row_number, (cells, sources) in enumerate(pairs, 1):
                _check_shape(row_number, len(cells))
                unread += [
                    s.coordinate for c, s in zip(cells, sources, strict=False)
                    if c.value is None and s.data_type == "f"
                ]  # fmt: skip
                texts = tuple(_cell_text(c.value) for c in cells)
                if any(texts):
                    rows.append((row_number, texts))
            if unread:
                message = (
                    f"Formulas without a saved result in {', '.join(unread[:10])}. Open and save in Excel."
                )
                findings.append(Finding("FORMULA_WITHOUT_VALUE", message, page=number))
            pages.append(_sheet(number, sheet.title, rows))
    except FileRejected:
        raise
    except Exception as error:
        raise FileRejected("UNREADABLE_FILE", "The workbook is damaged and cannot be read.") from error
    finally:
        values.close()
        formulas.close()
    return pages, findings


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime) and not (value.hour or value.minute or value.second):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return _clean(str(value))
