"""Read scanned pages with the text recognition built into PyMuPDF (Tesseract). Nothing leaves the machine.

Recognition makes two kinds of mistakes: wrong characters, and text it skips without a word. So every page is
read twice at different sizes, and all ink that no word accounts for is reported. The result has the same form
as a digital page, and everything taken from it must be confirmed by a person.
"""

import hashlib
import re
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf

from packages.extraction.model import Line

TESSDATA = Path(__file__).with_name("tessdata")
DPI = 300
MAX_SIDE = 5000  # pixels; stops an oversized page from exhausting memory
SIZES = (1.0, 1.4)  # every page is read at both sizes
CLOSE_UP = 2.0  # a place where the two differ is read once more on its own, at this size
MAX_CLOSE_UPS = 30  # per page; a page with more differences is a bad copy anyway
MAX_SKEW = 3.0  # degrees
_DESCENDS = re.compile(r"[gjpqyQ,;()\[\]{}/|$_]")
_SAME_SHAPE = set("cosuvwxz")
_TALL = re.compile(r"[A-Zbdfhklt0-9]")

Box = tuple[float, float, float, float]
Word = tuple[float, float, float, float, str]


@dataclass
class Recognised:
    lines: list[Line] = field(default_factory=list)
    words: list[Word] = field(default_factory=list)
    tables: list[list[list[str]]] = field(default_factory=list)
    differing: list[tuple[str, str, Box]] = field(default_factory=list)  # (used, other reading, where)
    unread: int = 0  # places with ink but without a word
    dpi: int | None = None  # how finely the page was scanned, if it is one picture
    # Each piece of text with its place, so that a person can correct it. `box` is where it stands on the
    # straightened page, `at` where it is seen on the picture. A corrected one also has `was`.
    pieces: list[dict[str, Any]] = field(default_factory=list)
    lost: list[dict[str, Any]] = field(default_factory=list)  # corrections that do not fit what is read


def looks_scanned(page: pymupdf.Page, characters: int, least_characters: int) -> bool:
    """A page without real text, or one picture with, at most, an invisible text layer of unknown quality."""
    area = abs(page.rect)
    if any(abs(pymupdf.Rect(i["bbox"]) & page.rect) > 0.7 * area for i in page.get_image_info()):
        return True
    return characters < least_characters and bool(page.get_images() or page.get_drawings())


def _resolution(page: pymupdf.Page) -> int | None:
    large = [i for i in page.get_image_info() if abs(pymupdf.Rect(i["bbox"])) > 0.5 * abs(page.rect)]
    # The box of a tilted picture is a little larger than the picture, which hardly matters here.
    return min((round(i["width"] / pymupdf.Rect(i["bbox"]).width * 72) for i in large), default=None)


@dataclass(frozen=True)
class _Seen:
    """What the engine found on a page, before anyone corrected it."""

    words: tuple[Word, ...]
    cells: tuple[tuple[tuple[Box, ...], ...], ...]  # tables, rows, cells
    differing: tuple[tuple[str, str, Box], ...]
    unread: tuple[Box, ...]
    dpi: int | None
    turn: tuple[float, float, float]  # slope and centre


# Recognition takes seconds per page and does not depend on corrections. So the last pages are remembered, and
# reading a document again after a correction is quick. The key is the picture itself.
_REMEMBERED: OrderedDict[bytes, _Seen] = OrderedDict()
REMEMBER_PAGES = 200


def recognise(page: pymupdf.Page, corrections: Sequence[dict[str, Any]] = ()) -> Recognised:
    scale = min(DPI / 72, MAX_SIDE / max(page.rect.width, page.rect.height, 1))
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
    key = hashlib.sha256(f"{pixmap.width} {pixmap.height} {scale}".encode() + pixmap.samples).digest()
    seen = _REMEMBERED.pop(key, None) or _look(page, pixmap, scale)
    _REMEMBERED[key] = seen
    while len(_REMEMBERED) > REMEMBER_PAGES:
        _REMEMBERED.popitem(last=False)
    return _arranged(seen, corrections)


def _look(page: pymupdf.Page, pixmap: pymupdf.Pixmap, scale: float) -> _Seen:
    gray = np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.stride)[:, : pixmap.width]
    limit = _threshold(gray)
    turn = _slope(gray < limit, scale), pixmap.width / 2, pixmap.height / 2
    gray = _straighten(gray, turn[0])
    paper = int(np.median(gray))
    # Table borders are often thin and pale, so they are looked for with a more generous limit than text.
    across, down = _rules(gray < limit + 0.7 * (paper - limit), scale)
    clean = gray.copy()
    for y0, y1, x0, x1 in [*across, *((a, b, c, d) for c, d, a, b in down)]:
        clean[max(y0 - 2, 0) : y1 + 3, max(x0 - 2, 0) : x1 + 3] = paper

    ink = clean < limit
    # An even background, so that the engine does not look for words in the grain of the paper.
    # The soft edges of the letters are darker than that and stay, because the engine needs them.
    even = max(paper - max(3 * _grain(gray), 6), (limit + paper) / 2)
    clean = np.where(clean > even, np.uint8(paper), clean)
    words, second = (_measured(_read(clean, scale, size), ink, scale) for size in SIZES)
    differing = _differences(words, second)
    unread = _unread(ink, [*words, *second], scale)
    if differing:
        words = _settled(words, second, lambda box: _close_up(clean, box, scale, paper))
    words = [w for w in words if re.search(r"[^\W_]", w[4])]
    cells = _cells(across, down, scale)
    words = _short_cells(words, [c for t in cells for row in t for c in row], differing,
                         lambda box: _close_up(clean, box, scale, paper))  # fmt: skip
    return _Seen(
        tuple(words),
        tuple(tuple(map(tuple, table)) for table in cells),
        tuple(differing),
        tuple(unread),
        _resolution(page),
        (turn[0], turn[1] / scale, turn[2] / scale),
    )


def _arranged(seen: _Seen, corrections: Sequence[dict[str, Any]]) -> Recognised:
    """Put the words, corrected where a person did so, into lines and tables."""
    result, words, cells = Recognised(dpi=seen.dpi), list(seen.words), seen.cells
    outside = [w for w in words if not any(_holds(c, w) for t in cells for row in t for c in row)]
    body = _body_height(outside or words)
    words, applied, result.lost = _corrected(words, corrections, body)
    places: list[Box] = [tuple(c["box"]) for c in applied]

    def settled(box: Box) -> bool:
        return any(_holds(b, (*box, "")) for b in places)

    result.differing = [d for d in seen.differing if not settled(d[2])]
    result.unread = sum(not settled(b) for b in seen.unread)
    result.tables = [[[_inside(words, cell) for cell in row] for row in table] for table in cells]
    outside = [w for w in words if not any(_holds(c, w) for t in cells for row in t for c in row)]
    ordered: list[Word] = []
    all_cells = [c for t in cells for r in t for c in r]
    rows = [*_text_rows(outside), *(row for c in all_cells for row in _text_rows(_within(words, c)))]
    rows.sort(key=lambda row: (round(min(w[1] for w in row) / 4), row[0][0]))
    for row in rows:
        result.lines.append(_line(row, body))
        ordered += row

    def seen_at(word: Word) -> Word:
        """Where it stands on the original, slightly turned page."""
        return _turned_back(word, *seen.turn)

    result.words = [seen_at(w) for w in ordered]
    pieces = [{"box": c["box"], "was": c["was"], "text": c["text"]} for c in applied]
    for row in rows:
        if not any(_holds(b, w) for b in places for w in row):
            box = (
                row[0][0] - 1,
                min(w[1] for w in row) - 1,
                max(w[2] for w in row) + 1,
                max(w[3] for w in row) + 1,
            )
            pieces.append({"box": box, "text": " ".join(w[4] for w in row)})
    for c in all_cells:
        if not _within(words, c) and not any(_holds(c, (*b, "")) for b in places):
            pieces.append({"box": (c[0] + 1.5, c[1] + 1.5, c[2] - 1.5, c[3] - 1.5), "text": ""})
    pieces.sort(key=lambda p: (round(p["box"][1] / 4), p["box"][0]))
    for p in pieces:
        p["box"] = [round(float(v), 1) for v in p["box"]]
        p["at"] = [round(float(v), 1) for v in seen_at((*p["box"], ""))[:4]]
    result.pieces = pieces
    return result


def _corrected(
    words: list[Word], corrections: Sequence[dict[str, Any]], body: float
) -> tuple[list[Word], list[dict[str, Any]], list[dict[str, Any]]]:
    """Put a person's text in place of what was read. A correction counts only if the reading is still the
    one that the person saw. Returns the words, the corrections used and the others."""
    applied, lost = [], []
    for c in corrections:
        box: Box = tuple(c["box"])
        if _inside(words, box) != c["was"]:
            lost.append(c)
            continue
        old = _within(words, box)
        words = [w for w in words if w not in old]
        level = [w[3] for w in old if not _DESCENDS.search(w[4])] or [w[3] for w in old]
        height = _capital_height(old) or body
        base = float(np.median(level)) if level else (box[1] + box[3] + height) / 2
        parts, x = c["text"].split(), box[0] + 1
        step = (box[2] - box[0] - 2) / max(len(c["text"]), 1)
        for part in parts:
            words.append((x, base - height, x + len(part) * step, base, part))
            x += (len(part) + 1) * step
        applied.append(c)
    return words, applied, lost


# --- the picture -------------------------------------------------------------------------------


def _threshold(gray: np.ndarray) -> int:
    """The gray value that separates ink from paper.

    Otsu's method finds the best split, but on a nearly empty page that is within the paper's own grain. So
    ink must also be clearly darker than the paper varies.
    """
    counts = np.bincount(gray.ravel(), minlength=256).astype(float)
    below, values = np.cumsum(counts), np.cumsum(counts * np.arange(256))
    above = below[-1] - below
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = below * above * (values / below - (values[-1] - values) / above) ** 2
    best = int(np.argmax(np.nan_to_num(spread))) + 1
    paper = float(np.median(gray))
    return int(max(min(best, paper - max(5 * _grain(gray), 30)), 40))


def _grain(gray: np.ndarray) -> float:
    """How much the brightness of the paper varies, as a standard deviation."""
    part = gray[::4, ::4].astype(float)
    return 1.48 * float(np.median(np.abs(part - np.median(part))))


def _slope(ink: np.ndarray, scale: float) -> float:
    """How much the lines of text fall per pixel to the right. Lines are sharpest when they are level."""
    step = max(int(scale * 72 / 100), 1)
    small = ink[::step, ::step]
    strips = np.array_split(np.arange(small.shape[1]), 40)
    profiles = [(s.mean(), small[:, s].sum(axis=1).astype(float)) for s in strips if len(s)]

    def sharpness(slope: float) -> float:
        total = sum(np.roll(p, -round(x * slope)) for x, p in profiles)
        return float(np.square(np.diff(total)).sum())

    best = 0.0
    for width, count in ((MAX_SKEW, 25), (0.25, 11)):
        tries = [best + np.tan(np.radians(a)) for a in np.linspace(-width, width, count)]
        best = max([best, *tries], key=sharpness)
    return best if abs(best) > 0.0005 else 0.0


def _straighten(gray: np.ndarray, slope: float) -> np.ndarray:
    """Turn by a small angle around the centre, done as two shifts: columns up or down, then rows sideways."""
    if not slope:
        return gray
    out, paper = gray.copy(), int(np.median(gray))
    for turned in (False, True):
        view = out.T if turned else out  # the second time, rows take the place of columns
        from_centre = np.arange(view.shape[1]) - view.shape[1] / 2
        shifts = np.round(from_centre * (slope if turned else -slope)).astype(int)
        source = view.copy()
        for shift in np.unique(shifts):
            columns = shifts == shift
            view[:, columns] = np.roll(source[:, columns], shift, axis=0)
            if shift > 0:
                view[:shift, columns] = paper
            elif shift < 0:
                view[shift:, columns] = paper
    return out


def _turned_back(word: Word, slope: float, centre_x: float, centre_y: float) -> Word:
    x0, y0, x1, y1, text = word
    left = x0 - ((y0 + y1) / 2 - centre_y) * slope
    drop = (left + (x1 - x0) / 2 - centre_x) * slope
    return (left, y0 + drop, left + x1 - x0, y1 + drop, text)


# --- table borders -----------------------------------------------------------------------------


def _rules(ink: np.ndarray, scale: float) -> tuple[list, list]:
    """Printed lines as (first, last) thickness and (start, end), horizontal ones first."""
    across = _long_runs(ink, int(40 * scale), int(4 * scale))
    down = _long_runs(ink.T, int(11 * scale), int(4 * scale))
    near = 2 * scale
    # The stem of a large letter is also a long run, but a cell border ends at horizontal lines.
    down = [
        d
        for d in down
        if all(any(abs((a[0] + a[1]) / 2 - end) < near and a[2] - near < d[0] < a[3] + near for a in across)
               for end in d[2:])
    ]  # fmt: skip
    return across, down


def _long_runs(ink: np.ndarray, least: int, thickest: int) -> list[tuple[int, int, int, int]]:
    # A line in a scan is not perfectly even, so neighbouring rows help each other.
    thick = ink.copy()
    thick[1:] |= ink[:-1]
    thick[:-1] |= ink[1:]
    if thick.shape[1] <= least:
        return []
    sums = np.cumsum(np.pad(thick, ((0, 0), (1, 0))), axis=1, dtype=np.int32)
    dense = (sums[:, least:] - sums[:, :-least]) >= 0.96 * least
    found: list[list[int]] = []
    for row in np.flatnonzero(dense.any(axis=1)):
        edges = np.flatnonzero(np.diff(np.pad(dense[row].astype(np.int8), 1)))
        for start, stop in zip(edges[::2], edges[1::2], strict=True):
            start, stop = int(start), int(stop) - 1 + least
            for f in found:
                if 0 <= row - f[1] <= 2 and start < f[3] and stop > f[2]:
                    f[1], f[2], f[3] = int(row), min(f[2], start), max(f[3], stop)
                    break
            else:
                found.append([int(row), int(row), start, stop])
    return [tuple(f) for f in found if f[1] - f[0] <= thickest]


def _cells(across: list, down: list, scale: float) -> list[list[list[Box]]]:
    """Tables as rows of cells, in points."""
    near = 4 * scale
    tables: list[list[list[Box]]] = []
    levels: list[tuple[int, int, int, int]] = []
    for line in sorted(across):  # a border may be found in several pieces, side by side
        last = levels[-1] if levels else None
        if last and line[0] - last[1] <= near:
            levels[-1] = (last[0], max(last[1], line[1]), min(last[2], line[2]), max(last[3], line[3]))
        else:
            levels.append(line)
    previous_bottom = None
    for upper in levels:
        below = [a for a in levels if a[0] > upper[1] + near and a[2] < upper[3] and a[3] > upper[2]]
        if not below:
            continue
        lower = min(below)
        top, bottom = (upper[0] + upper[1]) / 2, (lower[0] + lower[1]) / 2
        sides = sorted((d[0] + d[1]) / 2 for d in down if d[2] < top + near and d[3] > bottom - near)
        sides = [s for i, s in enumerate(sides) if i == 0 or s - sides[i - 1] > near]
        if len(sides) < 2:
            continue
        row = [(a / scale, top / scale, b / scale, bottom / scale)
               for a, b in zip(sides, sides[1:], strict=False)]  # fmt: skip
        if previous_bottom is None or abs(previous_bottom - top) > near:
            tables.append([])
        tables[-1].append(row)
        previous_bottom = bottom
    return tables


# --- words -------------------------------------------------------------------------------------


def _read(gray: np.ndarray, scale: float, enlarge: float) -> list[Word]:
    height, width = gray.shape
    pixmap = pymupdf.Pixmap(pymupdf.csGRAY, width, height, gray.tobytes(), False)
    if enlarge != 1:
        pixmap = pymupdf.Pixmap(pixmap, int(width * enlarge), int(height * enlarge), None)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)  # it finds nothing at all in gray pictures
    pixmap.set_dpi(DPI, DPI)  # the size of the result follows from this
    data = pixmap.pdfocr_tobytes(compress=False, language="eng", tessdata=str(TESSDATA))
    factor = scale * enlarge * 72 / DPI
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        return [
            (*(v / factor for v in w[:4]), text)
            for w in pdf[0].get_text("words")
            if (text := w[4].replace("\x00", "").strip())
        ]


def _measured(words: list[Word], ink: np.ndarray, scale: float) -> list[Word]:
    """The engine's boxes are as tall as the row. Shrink each one to its own ink."""
    gap, found = int(1.2 * scale), []
    for x0, y0, x1, y1, text in words:
        top, left = max(int(y0 * scale), 0), max(int(x0 * scale), 0)
        rows = np.flatnonzero(ink[top : int(y1 * scale) + 1, left : int(x1 * scale) + 1].any(axis=1))
        if len(rows):
            runs = np.split(rows, np.flatnonzero(np.diff(rows) > gap) + 1)
            run = max(runs, key=len)
            y0, y1 = (top + int(run[0])) / scale, (top + int(run[-1]) + 1) / scale
        found.append((x0, y0, x1, y1, text))
    tall = _capital_height(found)
    return [
        # A letter such as C looks the same in both cases. Alone in a cell, only its height tells them apart.
        (*w[:4], w[4].upper()) if tall and w[4] in _SAME_SHAPE and w[3] - w[1] > 0.88 * tall else w
        for w in found
    ]


def _holds(box: Box, word: Word) -> bool:
    return box[0] <= (word[0] + word[2]) / 2 <= box[2] and box[1] <= (word[1] + word[3]) / 2 <= box[3]


def _within(words: list[Word], box: Box) -> list[Word]:
    return [w for w in words if _holds(box, w)]


def _inside(words: list[Word], box: Box) -> str:
    return " ".join(w[4] for row in _text_rows(_within(words, box)) for w in row)


def _text_rows(words: list[Word]) -> list[list[Word]]:
    """Words that stand on one line, from left to right. A wide gap starts a new piece of text."""
    rows: list[list[Word]] = []
    for word in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        middle = (word[1] + word[3]) / 2
        for row in rows:
            if any(min(w[3], word[3]) - max(w[1], word[1]) > 0.4 * min(w[3] - w[1], word[3] - word[1])
                   and abs((w[1] + w[3]) / 2 - middle) < 0.6 * max(w[3] - w[1], word[3] - word[1])
                   for w in row):  # fmt: skip
                row.append(word)
                break
        else:
            rows.append([word])
    pieces = []
    for row in rows:
        row.sort()
        start = 0
        for i in range(1, len(row)):
            if row[i][0] - row[i - 1][2] > 4 * (row[i][3] - row[i][1]):
                pieces.append(row[start:i])
                start = i
        pieces.append(row[start:])
    return pieces


def _capital_height(words: list[Word]) -> float | None:
    plain = [w[3] - w[1] for w in words if _TALL.search(w[4]) and not _DESCENDS.search(w[4])]
    return float(np.median(plain)) if plain else None


def _body_height(words: list[Word]) -> float:
    return _capital_height(words) or 7.0


def _line(words: list[Word], body: float) -> Line:
    size = round((_capital_height(words) or body) / 0.72, 1)
    base = float(np.median([w[3] for w in words if not _DESCENDS.search(w[4])] or [w[3] for w in words]))
    box = (words[0][0], base - 1.07 * size, max(w[2] for w in words), base + 0.3 * size)
    return Line(" ".join(w[4] for w in words), tuple(round(v, 1) for v in box), size)


def even_out(scans: Iterable[Recognised]) -> None:
    """Give all ordinary text of a document one size, so that small differences do not look like headings."""
    scans = list(scans)
    sizes = sorted((line.size, len(line.text)) for s in scans for line in s.lines)
    if not sizes:
        return
    # The size of the character in the middle, because most text is ordinary text.
    counts = np.cumsum([n for _, n in sizes])
    body = sizes[int(np.searchsorted(counts, counts[-1] / 2))][0]
    for s in scans:
        s.lines = [replace(x, size=body) if 0.75 * body < x.size < 1.2 * body else x for x in s.lines]


# --- doubts ------------------------------------------------------------------------------------


def _same_place(word: Word, words: list[Word]) -> str:
    return " ".join(w[4] for w in sorted(words) if _overlap(word, w) > 0.5)


def _differences(first: list[Word], second: list[Word]) -> list[tuple[str, str, Box]]:
    """Places where the two readings do not say the same. Single marks such as dashes do not matter."""
    found = []
    for word in first:
        other = _same_place(word, second)
        if _bare(other) != _bare(word[4]) and word[4] not in other.split():
            found.append((word[4], other, word[:4]))
    found += [("", w[4], w[:4]) for w in second if _bare(w[4]) and not _same_place(w, first)]
    return found


def _bare(text: str) -> str:
    return text.strip("-_|.,:;'\"~ ")


def _settled(first: list[Word], second: list[Word], close_up: Callable[[Box], str]) -> list[Word]:
    """Where the readings differ, use what a close look at that place says, if one of them said the same."""
    chosen, looks = [], 0
    for word in first:
        other = _same_place(word, second)
        if len(parts := _split(word, second)) > 1:  # only a space was missed
            chosen += parts
            continue
        if other and " " not in other and _bare(other) != _bare(word[4]) and looks < MAX_CLOSE_UPS:
            looks += 1
            if close_up(word[:4]) == other:
                word = (*word[:4], other)
        chosen.append(word)
    for word in second:
        if word not in chosen and _bare(word[4]) and not _same_place(word, first) and looks < MAX_CLOSE_UPS:
            looks += 1
            if close_up(word[:4]) == word[4]:
                chosen.append(word)
    return chosen


def _split(word: Word, second: list[Word]) -> list[Word]:
    """The neighbouring words of the second reading that together have exactly the same characters."""
    height = word[3] - word[1]
    near = sorted(
        w for w in second
        if abs(w[1] + w[3] - word[1] - word[3]) < height and w[2] > word[0] and w[0] < word[2] + 3 * height
    )  # fmt: skip
    for start in range(len(near)):
        text = ""
        for end in range(start, len(near)):
            text += near[end][4]
            if text == word[4]:
                return near[start : end + 1]
    return []


def _short_cells(
    words: list[Word],
    cells: list[Box],
    differing: list[tuple[str, str, Box]],
    close_up: Callable[[Box], str],
) -> list[Word]:
    """Look closely at cells such as a lone revision letter: without other letters around it, it is misread
    most easily, and there it matters most."""
    checked = list(words)
    for cell in cells:
        inside = _within(words, cell)
        if len(inside) != 1 or len(inside[0][4]) > 3:
            continue
        (word,), looked = inside, close_up(inside[0][:4])
        if looked and _bare(looked) != _bare(word[4]) and looked.lower() != word[4].lower():
            checked[checked.index(word)] = (*word[:4], looked)
            if not any(word[4] in pair for pair in differing):
                differing.append((looked, word[4], word[:4]))
    return checked


def _close_up(gray: np.ndarray, box: Box, scale: float, paper: int) -> str:
    x0, y0, x1, y1 = (int(v * scale) for v in (box[0] - 1.5, box[1] - 1.5, box[2] + 1.5, box[3] + 1.5))
    piece = np.pad(gray[max(y0, 0) : y1, max(x0, 0) : x1], int(10 * scale), constant_values=paper)
    return " ".join(w[4] for w in sorted(_read(piece, scale, CLOSE_UP)))


def _overlap(a: Word, b: Word) -> float:
    """The shared area as a part of the smaller word."""
    width, height = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    smaller = min((w[2] - w[0]) * (w[3] - w[1]) for w in (a, b))
    return max(width, 0) * max(height, 0) / smaller if smaller > 0 else 0.0


def _unread(ink: np.ndarray, words: list[Word], scale: float) -> list[Box]:
    """Separate places, about as large as a short word, whose ink belongs to no word."""
    left = ink.copy()
    pad = 2 * scale
    for x0, y0, x1, y1, _ in words:
        left[max(int(y0 * scale - pad), 0) : int(y1 * scale + pad), max(int(x0 * scale - pad), 0) : int(x1 * scale + pad)] = False  # fmt: skip # noqa: E501
    tile = max(int(6 * scale), 1)
    rows, columns = left.shape[0] // tile, left.shape[1] // tile
    if not rows or not columns:
        return []
    share = left[: rows * tile, : columns * tile].reshape(rows, tile, columns, tile).mean(axis=(1, 3))
    dark = {(int(r), int(c)) for r, c in np.argwhere(share > 0.06)}
    places: list[Box] = []
    while dark:
        group, waiting = [], [dark.pop()]
        while waiting:
            r, c = waiting.pop()
            group.append((r, c))
            near = {(r + i, c + j) for i in (-1, 0, 1) for j in (-1, 0, 1)} & dark
            dark -= near
            waiting += near
        if len(group) >= 2:
            down, right, size = [r for r, _ in group], [c for _, c in group], tile / scale
            places.append(
                (min(right) * size, min(down) * size, (max(right) + 1) * size, (max(down) + 1) * size)
            )
    return places
