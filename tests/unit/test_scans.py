"""Scanned pages: what is read must be right, and whatever is not read must be reported."""

import pymupdf
import pytest

from fixtures.synthetic_oem import build_documents as build
from fixtures.synthetic_oem.scan import scan
from packages.contracts.enums import ExtractionMethod
from packages.extraction import ocr, parsers
from packages.extraction.extractors import _misread_names, extract
from packages.extraction.model import REVIEW_BELOW, Extraction
from packages.extraction.ocr import _settled, recognise
from packages.extraction.parsers import parse


def read(name: str, data: bytes) -> Extraction:
    pages, findings = parse(name, data)
    result = extract(name, pages)
    result.findings = findings + result.findings
    return result


def facts(result: Extraction) -> set[tuple]:
    return {(c.page, c.subject_key, c.predicate, repr(sorted(c.object.items()))) for c in result.claims}


def codes(result: Extraction) -> set[str]:
    return {f.code for f in result.findings if f.severity == "REVIEW"}


def drawn(*lines: tuple[float, float, str], size: float = 10) -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page()
    for x, y, text in lines:
        page.insert_text((x, y), text, fontsize=size)
    return doc


@pytest.mark.parametrize(
    ("name", "how"),
    [
        ("ECN-0238.pdf", {"tilt": -2.2, "dpi": 150}),
        ("ECN-0241.pdf", {"tilt": 0.8, "grain": 12}),
        ("PX40-service-manual-r3-draft.pdf", {"tilt": 1.1, "dpi": 150, "quality": 35}),
    ],
)
def test_a_scan_gives_the_same_facts_as_the_original(name, how):
    original = (build.OUT / name).read_bytes()
    expected, found = read(name, original), read(name, scan(original, **how))
    assert facts(found) == facts(expected)
    assert vars(found.metadata) == vars(expected.metadata)
    assert "READ_FROM_SCAN" in codes(found) and "DUPLICATE_ROW" not in codes(found)
    for claim in found.claims:  # nothing from a picture may look certain
        assert claim.method is ExtractionMethod.RECOGNISED and claim.confidence < REVIEW_BELOW
    # The frame drawn around a quote must be at the right place on the tilted page.
    if name == "ECN-0241.pdf":
        boxes = {c.predicate: c.locator["boxes"][0] for c in expected.claims}
        for claim in found.claims:
            if claim.predicate == "PROHIBITS_REVISION":
                assert abs(claim.locator["boxes"][0][1] - boxes[claim.predicate][1]) < 12


def test_an_invisible_text_layer_is_not_trusted():
    """Scanners often add one. It may say something else than the picture that people see."""
    data = scan((build.OUT / "ECN-0241.pdf").read_bytes())
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        text = "SEAL-204 Revision D supersedes Revision B for machines PX40-1000 onward."
        doc[1].insert_text((60, 185), text, render_mode=3)
        result = read("e.pdf", doc.tobytes())
    assert "D" not in {c.object.get("revision") for c in result.claims}
    assert {c.object["revision"] for c in result.claims if c.predicate == "SUPERSEDES_REVISION"} == {"C"}


def test_what_cannot_be_read_is_reported():
    with drawn((60, 80, "Procedure SP-01."), (60, 100, "Step 1. Fit the seal.")) as doc:
        page = recognise(doc[0])
        assert (page.unread, page.differing) == (0, [])
        assert [line.text for line in page.lines] == ["Procedure SP-01.", "Step 1. Fit the seal."]
        doc[0].draw_circle((450, 150), 25, width=3)  # a stamp
        assert recognise(doc[0]).unread >= 1
        for i in range(12):  # a scribble, as a note by hand
            doc[0].draw_line((200 + 5 * i, 300), (205 + 5 * i, 320 if i % 2 else 285), width=1.5)
        page = recognise(doc[0])
        assert page.unread >= 2 or page.differing


def test_a_page_on_its_side_is_not_accepted_quietly():
    data = scan((build.OUT / "ECN-0241.pdf").read_bytes(), dpi=150)
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            page.set_rotation(90)
        result = read("e.pdf", doc.tobytes())
    assert result.claims == [] and "TYPE_UNCERTAIN" in codes(result)


@pytest.mark.parametrize("dpi", [150, 200])
def test_a_nearly_empty_grainy_page_is_read_and_nothing_is_invented(dpi):
    with drawn((60, 80, "Step 1. Fit the seal.")) as doc:
        data = scan(doc.tobytes(), tilt=2.0, dpi=dpi, grain=14)
    with pymupdf.open(stream=data, filetype="pdf") as picture:
        page = recognise(picture[0])
    assert [line.text for line in page.lines] == ["Step 1. Fit the seal."] and page.unread == 0


def test_a_missed_space_is_put_back():
    joined = [(10.0, 0.0, 60.0, 10.0, "ORG-052is")]
    apart = [(10.0, 0.0, 48.0, 10.0, "ORG-052"), (50.0, 0.0, 60.0, 10.0, "is")]
    assert _settled(joined, apart, lambda box: "") == apart
    narrow = [(10.0, 0.0, 48.0, 10.0, "ORG-052is")]  # the engine's box may leave out the second word
    assert _settled(narrow, apart, lambda box: "is") == apart
    changed = [apart[0], (*apart[1][:4], "ls")]
    assert _settled(joined, changed, lambda box: "") == joined


def test_a_page_is_recognised_only_once(monkeypatch):
    looks, original = [], ocr._look
    monkeypatch.setattr(ocr, "_look", lambda *a: looks.append(1) or original(*a))
    monkeypatch.setattr(ocr, "_REMEMBERED", type(ocr._REMEMBERED)())
    with drawn((60, 80, "Step 1. Fit the seal."), (60, 100, "Step 2. Stop.")) as doc:
        first = recognise(doc[0])
        box = first.pieces[0]["box"]
        change = {"page": 1, "box": box, "was": "Step 1. Fit the seal.", "text": "Step 1. Fit the ring."}
        second = recognise(doc[0], [change])
        assert [x.text for x in second.lines] == ["Step 1. Fit the ring.", "Step 2. Stop."]
        assert second.pieces[0]["was"] == change["was"] and len(looks) == 1
        again = recognise(doc[0], [{**change, "was": "Something else"}])
        assert (len(again.lost), [x.text for x in again.lines]) == (1, [x.text for x in first.lines])
        doc[0].insert_text((60, 120), "Step 3. Start.", fontsize=10)  # another picture
        assert len(recognise(doc[0]).lines) == 3 and len(looks) == 2


def test_a_correction_settles_what_was_disputed_or_unread_there():
    here, there = (10.0, 10.0, 60.0, 20.0), (10.0, 40.0, 60.0, 50.0)
    differing = (("ORG-082", "ORG-052", here), ("x", "y", there))
    seen = ocr._Seen(((*here, "ORG-082"),), (), differing, (here, there), 300, (0.0, 0.0, 0.0))
    before = ocr._arranged(seen, [])
    assert (len(before.differing), before.unread) == (2, 2)
    after = ocr._arranged(seen, [{"box": before.pieces[0]["box"], "was": "ORG-082", "text": "ORG-052"}])
    assert ([d[:2] for d in after.differing], after.unread) == ([("x", "y")], 1)


def test_an_empty_cell_can_be_filled():
    cell = (0.0, 0.0, 50.0, 20.0)
    seen = ocr._Seen((), (((cell,),),), (), (), 300, (0.0, 0.0, 0.0))
    (piece,) = ocr._arranged(seen, []).pieces
    assert piece["text"] == ""
    filled = ocr._arranged(seen, [{"box": piece["box"], "was": "", "text": "PX40-1600 onward"}])
    assert filled.tables == [[["PX40-1600 onward"]]]


def test_a_lone_letter_in_a_cell_is_looked_at_closely():
    cell, other = (0.0, 0.0, 50.0, 20.0), (50.0, 0.0, 99.0, 20.0)
    words, differing = [(10.0, 5.0, 16.0, 12.0, "Cc"), (55.0, 5.0, 90.0, 12.0, "PX40-1600")], []
    checked = ocr._short_cells(words, [cell, other], differing, lambda box: "C")
    assert [w[4] for w in checked] == ["C", "PX40-1600"]
    assert [d[:2] for d in differing] == [("C", "Cc")]


def test_a_document_cannot_keep_the_worker_busy_for_long(monkeypatch):
    monkeypatch.setattr(parsers, "MAX_SCAN_SECONDS", 0)
    with drawn((60, 80, "Step 1. Fit the seal.")) as doc:
        _, findings = parse("a.pdf", scan(doc.tobytes()))
    assert {f.code for f in findings} == {"PAGE_NOT_READ"}


def test_a_coarse_scan_is_reported():
    with drawn((60, 80, "Step 1. Fit the seal.")) as doc:
        for dpi, reported in ((100, True), (150, False)):
            _, findings = parse("a.pdf", scan(doc.tobytes(), tilt=2.0, dpi=dpi))
            assert ("LOW_RESOLUTION" in {f.code for f in findings}) is reported


def test_a_misread_name_is_reported():
    result = Extraction()
    page = parsers.Page(
        1, "Install SEAL-2O4 or 5EAL-204 on PX40-I642, see ECN-0241 of 2026-11-01.", recognised=True
    )

    _misread_names([page], result)
    (finding,) = result.findings
    assert finding.code == "NAME_UNCLEAR"
    assert all(n in finding.message for n in ("SEAL-2O4", "5EAL-204", "PX40-I642"))
    assert "ECN-0241" not in finding.message and "2026" not in finding.message


def test_a_dispute_is_settled_only_by_a_matching_close_look():
    here, there = (10.0, 10.0, 20.0, 20.0), (40.0, 10.0, 50.0, 20.0)
    first, second = [(*here, "Cc")], [(*here, "C"), (*there, "PX40-1600")]
    assert [w[4] for w in _settled(first, second, lambda box: {here: "C"}.get(box, ""))] == ["C"]
    assert [w[4] for w in _settled(first, second, lambda box: "G")] == ["Cc"]
    looks = {here: "Cc", there: "PX40-1600"}
    assert [w[4] for w in _settled(first, second, looks.get)] == ["Cc", "PX40-1600"]


def test_a_disputed_value_is_marked(monkeypatch):
    original = ocr.recognise

    def differing(page, corrections):
        result = original(page, corrections)
        result.differing.append(("PX40-1600", "PX40-1800", (0, 0, 1, 1)))
        return result

    monkeypatch.setattr(parsers, "recognise", differing)
    result = read("e.pdf", scan((build.OUT / "ECN-0241.pdf").read_bytes()))
    marked = {c.predicate for c in result.claims if c.confidence < 0.5}
    assert "SUPERSEDES_REVISION" in marked and "RETAINS_REVISION" not in marked
    assert "READINGS_DIFFER" in codes(result)


def test_only_so_many_scanned_pages_are_read(monkeypatch):
    monkeypatch.setattr(parsers, "MAX_SCANNED_PAGES", 1)
    result = read("e.pdf", scan((build.OUT / "ECN-0241.pdf").read_bytes(), dpi=150))
    assert [f.page for f in result.findings if f.code == "PAGE_NOT_READ"] == [2]


def test_steps_are_never_lost_in_silence(tmp_path, monkeypatch):
    """Digital files too: a step in large print, and a notice without its applicability section."""
    monkeypatch.setattr(build, "OUT", tmp_path)
    cover = [["Field", "Value"], ["Product family", "PX-40 pump"], ["Manual revision", "Revision 7"],
             ["Status", "RELEASED"], ["Issued date", "2026-01-10"]]  # fmt: skip
    first = [build.h1("PX-40 Service Manual"), build._table(cover, [45, 120])]
    build._pdf("m.pdf", "T", [first, ["Procedure SP-01.", "Step 1. Stop.", build.h2("Step 2. Drain it.")]])
    manual = read("m.pdf", (tmp_path / "m.pdf").read_bytes())
    assert any("Step 2" in f.message for f in manual.findings if f.code == "STATEMENT_NOT_READ")
    build._pdf("e.pdf", "T", [[build.h1("Engineering Change Notice ECN-0900")]])
    assert "SECTION_MISSING" in codes(read("e.pdf", (tmp_path / "e.pdf").read_bytes()))


def test_a_border_found_in_pieces_gives_each_row_once():
    across = [(100, 102, 0, 200), (103, 104, 190, 400), (200, 201, 0, 210), (199, 202, 205, 400),
              (300, 301, 0, 400)]  # fmt: skip
    down = [(0, 2, 100, 301), (200, 202, 100, 301), (398, 400, 100, 301)]
    (table,) = ocr._cells(across, down, 4.0)
    assert [len(row) for row in table] == [2, 2]
