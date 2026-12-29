"""The documents, the seed data and the list of deliberate discrepancies must agree."""

import hashlib
from collections import defaultdict

import pytest

from fixtures.synthetic_oem import build_documents
from packages.domain import models as m
from packages.domain.corpus import Corpus, normalise


def test_committed_documents_match_the_generator(tmp_path, monkeypatch):
    def checksums() -> dict[str, str]:
        folders = (build_documents.OUT, build_documents.CORRECTED, build_documents.DRAFTS)
        files = [p for folder in folders for p in folder.iterdir()]
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}

    committed = checksums()
    for name in ("OUT", "CORRECTED", "DRAFTS"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(build_documents, name, tmp_path / name)
    build_documents.main()
    assert checksums() == committed and len(committed) == 14


def test_every_page_carries_the_fictional_notice(corpus: Corpus):
    assert [p.id for p in corpus.pages.values() if "FICTIONAL DEMO DATA" not in p.extracted_text] == []


def test_every_quote_is_on_its_cited_page(corpus: Corpus):
    missing = [
        c.id
        for c in corpus.claims.values()
        if normalise(c.quote) not in normalise(corpus.pages[c.page_id].extracted_text)
    ]
    assert missing == []


def test_table_locators_point_at_the_quoted_row(corpus: Corpus):
    files = {v.id: v.source_uri.rsplit("/", 1)[1] for v in corpus.of(m.DocumentVersion)}
    checked = 0
    for claim in corpus.claims.values():
        if "row" in claim.locator:
            _, rows = corpus._read_rows(corpus.dir / files[corpus.pages[claim.page_id].document_version_id])
            assert " | ".join(dict(rows)[claim.locator["row"]]) == claim.quote
            checked += 1
    assert checked == 82


def test_change_notice_items_match_their_quotes(corpus: Corpus):
    """The structured range the rules will use must say what the quoted sentence says."""
    ranges = {r.id: r for r in corpus.of(m.SerialRange)}
    for item in corpus.of(m.ChangeNoticeItem):
        claim, serials = corpus.claims[item.evidence_id], ranges[item.serial_range_id]
        part, new = item.new_revision_id.removeprefix("rev_").rsplit("_", 1)
        previous = item.previous_revision_id.rsplit("_", 1)[1]
        assert (claim.subject_key, claim.object["revision"], claim.object["previous_revision"]) == (
            part,
            new,
            previous,
        )
        assert (claim.object["serial_from"], claim.object.get("serial_to")) == (
            serials.start_value,
            serials.end_value,
        )
        for value in filter(None, (part, serials.start_value, serials.end_value)):
            assert value in claim.quote


def test_procedure_links_match_step_text(corpus: Corpus):
    steps = {s.id: s.instruction_text for s in corpus.of(m.ProcedureStep)}
    revisions = {r.id: r.revision_code for r in corpus.of(m.PartRevision)}
    linked = defaultdict(set)
    words = {6: "six", 2: "two"}
    for link in corpus.of(m.ProcedurePartLink):
        part = link.part_id.removeprefix("part_")
        if link.stated_quantity:
            assert words[link.stated_quantity] in steps[link.procedure_step_id].split()
        if link.stated_serial_from:
            assert f"{link.stated_serial_from} onward" in steps[link.procedure_step_id]
        linked[link.procedure_step_id].add(part)
        stated = f"{part} Revision "
        if link.part_revision_id:
            assert stated + revisions[link.part_revision_id] in steps[link.procedure_step_id]
        else:
            assert part in steps[link.procedure_step_id] and stated not in steps[link.procedure_step_id]
    numbers = {p.part_number for p in corpus.of(m.Part)}
    for step_id, text in steps.items():
        assert linked[step_id] == {n for n in numbers if n in text}, step_id


def test_documents_disagree_only_where_intended(corpus: Corpus):
    """Compare every current source part by part and look for undeclared differences."""
    values: dict[tuple[str, str], set] = defaultdict(set)
    retired, unreleased, steps = set(), set(), {s.id: s for s in corpus.of(m.ProcedureStep)}
    for c in corpus.claims.values():
        if c.id.startswith(("ev_cat-r4_", "ev_bom-2026-11_")):
            values[c.subject_key, "revision"].add(c.object.get("revision") or c.object["child_revision"])
            values[c.subject_key, "quantity"].add(c.object["quantity"])
            values[c.subject_key, "serial_from"].add(c.object["serial_from"])
        elif c.id.startswith("ev_pm-"):
            status = c.object["lifecycle_status"]
            if status in ("OBSOLETE", "IN_REVIEW"):
                (retired if status == "OBSOLETE" else unreleased).add((c.subject_key, c.object["revision"]))
    for link in corpus.of(m.ProcedurePartLink):
        if steps[link.procedure_step_id].procedure_id.startswith("proc_man-r2") and link.part_revision_id:
            values[link.part_id.removeprefix("part_"), "revision"].add(
                link.part_revision_id.rsplit("_", 1)[1]
            )
    # Two facts the manual states in words rather than in a table.
    words = {"six": 6, "two": 2}
    values["SCR-825", "quantity"].add(
        words[corpus.claims["ev_man-r2_SP-04_s1"].quote.split(" SCR-825")[0].split()[-1]]
    )
    org = corpus.claims["ev_man-r2_SP-04_s4"].quote
    values["ORG-052", "quantity"].add(words[org.split()[1]])
    values["ORG-052", "serial_from"].add(org.split("from machine ")[1].split()[0])

    found = {key for key, seen in values.items() if len(seen) > 1}
    found |= {
        (part, "revision")
        for (part, attribute), seen in values.items()
        if attribute == "revision" and any((part, r) in retired | unreleased for r in seen)
    }
    # Different revisions legitimately start at different serials.
    found -= {(p, "serial_from") for p, a in found if a == "revision"}
    found |= {
        (i.new_revision_id.split("_")[1], "exclusions")
        for i in corpus.of(m.ChangeNoticeItem)
        for r in corpus.of(m.SerialRange)
        if r.id == i.serial_range_id and r.exclusions
    }
    declared = {(d["part"], d["attribute"]) for d in corpus.seed["intentional_discrepancies"]}
    assert found == declared


def test_discrepancy_evidence_exists(corpus: Corpus):
    cited = {e for d in corpus.seed["intentional_discrepancies"] for e in d["evidence"]}
    assert cited <= corpus.claims.keys()


@pytest.mark.parametrize(
    ("model", "low", "high"), [(m.Part, 10, 15), (m.Machine, 10, 20), (m.ChangeNotice, 2, 2)]
)
def test_corpus_size_follows_the_specification(corpus: Corpus, model, low, high):
    assert low <= len(corpus.of(model)) <= high
