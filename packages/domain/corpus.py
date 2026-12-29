"""Turn the synthetic document pack plus seed.yaml into linked records, without a database."""

import csv
import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any

import pymupdf
import yaml
from openpyxl import load_workbook

from packages.contracts.enums import ExtractionMethod
from packages.domain import models as m

FIXTURES = Path(__file__).parents[2] / "fixtures" / "synthetic_oem"
EXTRACTOR_VERSION = "gate0-seed-1"

_STEP = re.compile(r"Step (\d+)\. (.+?)(?= Step \d+\. |$)")
_PROCEDURE = re.compile(r"(\d+)\. (?P<title>[^.]+?) Procedure (?P<ref>SP-\d+)\.")


def normalise(text: str) -> str:
    """Collapse whitespace so that line wrapping does not affect quotes."""
    return " ".join(text.split())


def _day(value: str) -> date | None:
    return date.fromisoformat(value) if value else None


class Corpus:
    def __init__(self, fixtures: Path = FIXTURES, tenant: dict[str, str] | None = None) -> None:
        """`tenant` loads the same documents under another id and name, such as for the benchmark."""
        self.dir = fixtures / "documents"
        self.seed: dict[str, Any] = yaml.safe_load((fixtures / "seed.yaml").read_text(encoding="utf-8"))
        self.version: str = self.seed["corpus_version"]
        self.seed["tenant"] |= tenant or {}
        self.tenant_id: str = self.seed["tenant"]["id"]
        self.family: dict[str, str] = self.seed["product_family"]
        self.records: list[m.Base] = []
        self.pages: dict[str, m.DocumentPage] = {}
        self.claims: dict[str, m.EvidenceClaim] = {}

        self.records.append(m.Tenant(**self.seed["tenant"], status="ACTIVE"))
        self._add(m.ProductFamily, **self.family)
        self._load_documents()
        self._load_curated_claims()
        # Part revisions come first: BOM rows, notices and procedures all refer to them.
        for load in (
            self._load_part_master,
            self._load_boms,
            self._load_catalogs,
            self._load_machines,
            self._load_change_notices,
            self._load_procedures,
        ):
            load()

    def of(self, model: type[m.Base]) -> list[Any]:
        return [r for r in self.records if isinstance(r, model)]

    def _add(self, model: type[m.TenantOwned], **values: Any) -> Any:
        record = model(tenant_id=self.tenant_id, **values)
        self.records.append(record)
        return record

    # --- documents -----------------------------------------------------------------------------

    def _load_documents(self) -> None:
        for doc in self.seed["documents"]:
            self._add(m.Document, id=doc["id"], type=doc["type"], document_ref=doc["ref"], title=doc["title"])
            for v in doc["versions"]:
                path = self.dir / v["file"]
                self._add(
                    m.DocumentVersion,
                    id=f"dv_{v['key']}",
                    document_id=doc["id"],
                    version_label=v["label"],
                    status=v["status"],
                    authority_class=v["authority"],
                    product_family=self.family["code"] if path.suffix == ".pdf" else None,
                    issued_at=v.get("issued"),
                    effective_at=v.get("effective"),
                    source_uri=f"fixtures/synthetic_oem/documents/{v['file']}",
                    checksum_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    filename=v["file"],
                    size_bytes=path.stat().st_size,
                    declared={},
                )
                self._add(
                    m.ExtractionRun,
                    id=f"run_{v['key']}",
                    document_version_id=f"dv_{v['key']}",
                    state="READY",
                    published=True,
                    parser_version=EXTRACTOR_VERSION,
                    extractor_version=EXTRACTOR_VERSION,
                    attempts=1,
                    stages=[],
                    findings=[],
                    part_references=[],
                )
                for number, content in enumerate(self._read_pages(path), 1):
                    text = content["extracted_text"]
                    page = self._add(
                        m.DocumentPage,
                        id=f"pg_{v['key']}_{number}",
                        document_version_id=f"dv_{v['key']}",
                        run_id=f"run_{v['key']}",
                        number=number,
                        content_hash=hashlib.sha256(text.encode()).hexdigest(),
                        **content,
                    )
                    self.pages[page.id] = page

    def _read_pages(self, path: Path) -> list[dict[str, Any]]:
        if path.suffix == ".pdf":
            with pymupdf.open(path) as pdf:
                return [
                    {
                        "extracted_text": normalise(page.get_text()),
                        "width": page.rect.width,
                        "height": page.rect.height,
                    }
                    for page in pdf
                ]
        sheet, rows = self._read_rows(path)
        return [
            {
                "extracted_text": "\n".join(" | ".join(cells) for _, cells in rows),
                "sheet_name": sheet,
                "rows": [[number, cells] for number, cells in rows],
            }
        ]

    @staticmethod
    def _read_rows(path: Path) -> tuple[str | None, list[tuple[int, list[str]]]]:
        """Rows as (row number as shown in a spreadsheet, cell text)."""
        if path.suffix == ".csv":
            with path.open(encoding="utf-8", newline="") as f:
                return None, list(enumerate(csv.reader(f), 1))
        workbook = load_workbook(path, read_only=True)
        sheet = workbook.active
        rows = [
            (n, ["" if cell is None else str(cell) for cell in row])
            for n, row in enumerate(sheet.iter_rows(values_only=True), 1)
        ]
        workbook.close()
        return sheet.title, rows

    # --- evidence ------------------------------------------------------------------------------

    def _claim(self, id: str, page_id: str, method: ExtractionMethod, **values: Any) -> m.EvidenceClaim:
        if id in self.claims:
            raise ValueError(f"duplicate evidence id {id}")
        claim = self._add(
            m.EvidenceClaim,
            id=id,
            page_id=page_id,
            extraction_method=method.value,
            extractor_version=EXTRACTOR_VERSION,
            confidence=1.0,
            **values,
        )
        self.claims[id] = claim
        return claim

    def _load_curated_claims(self) -> None:
        for c in self.seed["claims"]:
            self._claim(
                c["id"],
                f"pg_{c['version']}_{c['page']}",
                ExtractionMethod.CURATED,
                locator={"page": c["page"]},
                quote=c["quote"],
                subject_type=c["subject"]["type"],
                subject_key=c["subject"]["key"],
                predicate=c["predicate"],
                object=c["object"],
            )

    def _table(
        self, key: str, header: str, claim_key: list[str], subject: tuple[str, str], predicate: str
    ) -> list[tuple[dict[str, str], str]]:
        """Create one claim per data row and return each row with its evidence id."""
        version = next(v for d in self.seed["documents"] for v in d["versions"] if v["key"] == key)
        sheet, rows = self._read_rows(self.dir / version["file"])
        start = next(i for i, (_, cells) in enumerate(rows) if cells[0] == header)
        names = rows[start][1]
        result = []
        for row_number, cells in rows[start + 1 :]:
            row = dict(zip(names, cells, strict=True))
            locator = {"row": row_number} if sheet is None else {"sheet": sheet, "row": row_number}
            claim = self._claim(
                "_".join([f"ev_{key}", *(row[k] for k in claim_key)]),
                f"pg_{key}_1",
                ExtractionMethod.TABULAR,
                locator=locator,
                quote=" | ".join(cells),
                subject_type=subject[0],
                subject_key=row[subject[1]],
                predicate=predicate,
                object={
                    k: int(v) if k in ("quantity", "item_ref") else v
                    for k, v in row.items()
                    if v and k not in ("data_notice", subject[1])
                },
            )
            result.append((row, claim.id))
        return result

    # --- structured records --------------------------------------------------------------------

    def _load_part_master(self) -> None:
        rows = self._table(
            "pm-2026-11", "part_number", ["part_number", "revision"], ("PART", "part_number"), "HAS_REVISION"
        )
        for number, description in dict.fromkeys((r["part_number"], r["description"]) for r, _ in rows):
            self._add(
                m.Part,
                id=f"part_{number}",
                product_family_id=self.family["id"],
                part_number=number,
                description=description,
            )
        for row, evidence in rows:
            self._add(
                m.PartRevision,
                id=f"rev_{row['part_number']}_{row['revision']}",
                part_id=f"part_{row['part_number']}",
                revision_code=row["revision"],
                lifecycle_status=row["lifecycle_status"],
                valid_from=_day(row["valid_from"]),
                valid_to=_day(row["valid_to"]),
                evidence_id=evidence,
            )
        for row, evidence in rows:
            # A revision still in review only proposes to replace its predecessor.
            if row["supersedes_revision"] and row["lifecycle_status"] != "IN_REVIEW":
                self._supersession(row["part_number"], row["revision"], row["supersedes_revision"], evidence)

    def _supersession(self, part: str, new: str, previous: str, evidence: str) -> None:
        self._add(
            m.PartRevisionSupersession,
            id=f"sup_{part}_{new}_{evidence}",
            new_revision_id=f"rev_{part}_{new}",
            previous_revision_id=f"rev_{part}_{previous}",
            evidence_id=evidence,
        )

    def _load_boms(self) -> None:
        for key in ("bom-2026-09", "bom-2026-11"):
            for row, evidence in self._table(
                key, "parent_part", ["child_part"], ("PART", "child_part"), "BOM_LISTS_REVISION"
            ):
                self._add(
                    m.BomItem,
                    id=f"bi_{key}_{row['child_part']}",
                    document_version_id=f"dv_{key}",
                    parent_revision_id=f"rev_{row['parent_part']}_{row['parent_revision']}",
                    child_revision_id=f"rev_{row['child_part']}_{row['child_revision']}",
                    item_ref=int(row["item_ref"]),
                    quantity=int(row["quantity"]),
                    serial_from=row["serial_from"],
                    evidence_id=evidence,
                )

    def _load_catalogs(self) -> None:
        # Catalog rows are kept as claims only; the spec has no separate catalog entity.
        for key in ("cat-r3", "cat-r4"):
            self._table(
                key, "part_number", ["part_number"], ("PART", "part_number"), "CATALOG_LISTS_REVISION"
            )

    def _load_machines(self) -> None:
        for row, evidence in self._table(
            "reg", "machine_serial", ["machine_serial"], ("MACHINE", "machine_serial"), "REGISTERED_AS"
        ):
            self._add(
                m.Machine,
                id=f"mc_{row['machine_serial']}",
                product_family_id=self.family["id"],
                serial=row["machine_serial"],
                build_date=date.fromisoformat(row["build_date"]),
                site=row["site"],
                evidence_id=evidence,
            )

    def _load_change_notices(self) -> None:
        effective = {v.id: v.effective_at for v in self.of(m.DocumentVersion)}
        for notice in self.seed["change_notices"]:
            ref, version_id = notice["ref"], f"dv_{notice['version']}"
            self._add(
                m.ChangeNotice,
                id=f"cn_{ref}",
                document_version_id=version_id,
                product_family_id=self.family["id"],
                change_ref=ref,
                status=notice["status"],
                effective_date=effective[version_id],
            )
            for item in notice["items"]:
                suffix = f"{ref}_{item['item_no']}"
                self._add(
                    m.SerialRange,
                    id=f"sr_{suffix}",
                    product_family_id=self.family["id"],
                    start_value=item["serial_from"],
                    end_value=item["serial_to"],
                    exclusions=item["exclusions"],
                )
                self._add(
                    m.ChangeNoticeItem,
                    id=f"cni_{suffix}",
                    change_notice_id=f"cn_{ref}",
                    item_no=item["item_no"],
                    previous_revision_id=f"rev_{item['part']}_{item['previous']}",
                    new_revision_id=f"rev_{item['part']}_{item['new']}",
                    serial_range_id=f"sr_{suffix}",
                    evidence_id=item["evidence"],
                )
                self._supersession(item["part"], item["new"], item["previous"], item["evidence"])

    def _load_procedures(self) -> None:
        for page in list(self.pages.values()):
            found = _PROCEDURE.search(page.extracted_text)
            if not page.id.startswith("pg_man-") or not found:
                continue
            key, ref = page.id.split("_")[1], found["ref"]
            procedure_id = f"proc_{key}_{ref}"
            self._add(
                m.Procedure,
                id=procedure_id,
                document_version_id=page.document_version_id,
                procedure_ref=ref,
                title=found["title"],
            )
            for number, text in _STEP.findall(page.extracted_text):
                claim = self._claim(
                    f"ev_{key}_{ref}_s{number}",
                    page.id,
                    ExtractionMethod.PATTERN,
                    locator={"page": page.number, "procedure": ref, "step": int(number)},
                    quote=text,
                    subject_type="PROCEDURE",
                    subject_key=ref,
                    predicate="HAS_STEP",
                    object={"step_no": int(number), "text": text},
                )
                self._add(
                    m.ProcedureStep,
                    id=f"{procedure_id}_s{number}",
                    procedure_id=procedure_id,
                    step_no=int(number),
                    instruction_text=text,
                    evidence_id=claim.id,
                )
        for link in self.seed["procedure_part_links"]:
            step_id = f"proc_{link['version']}_{link['procedure']}_s{link['step']}"
            step = self.claims[f"ev_{link['version']}_{link['procedure']}_s{link['step']}"]
            self._claim(
                f"{step.id}_{link['part']}",
                step.page_id,
                ExtractionMethod.CURATED,
                locator=step.locator,
                quote=step.quote,
                subject_type="PROCEDURE",
                subject_key=link["procedure"],
                predicate="USES_PART",
                object={"step_no": link["step"]}
                | {
                    k: link[k]
                    for k in ("part", "revision", "relation", "quantity", "serial_from")
                    if link.get(k)
                },
            )
            self._add(
                m.ProcedurePartLink,
                id=f"ppl_{step_id}_{link['part']}",
                procedure_step_id=step_id,
                part_id=f"part_{link['part']}",
                part_revision_id=f"rev_{link['part']}_{link['revision']}" if link["revision"] else None,
                relation_type=link["relation"],
                stated_quantity=link.get("quantity"),
                stated_serial_from=link.get("serial_from"),
            )
