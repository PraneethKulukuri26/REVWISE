"""Render the fictional HydraFlow PX-40 document pack.

    uv run python -m fixtures.synthetic_oem.build_documents

Output is byte-for-byte reproducible, so document checksums stay stable between runs.
Deliberate discrepancies between documents are listed in seed.yaml; anything else is a bug.
"""

import csv
import io
import re
import zipfile
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).parent / "documents"
DRAFTS = Path(__file__).parent / "drafts"  # not loaded; for checking a change before its release
CORRECTED = Path(__file__).parent / "corrected"  # not loaded at first; for showing how a conflict is resolved
NOTICE = "FICTIONAL DEMO DATA - HydraFlow Manufacturing and all identifiers are invented"

_styles = getSampleStyleSheet()
BODY = ParagraphStyle("body", parent=_styles["BodyText"], fontSize=10, leading=14, spaceAfter=6)
CELL = ParagraphStyle("cell", parent=BODY, fontSize=9, leading=11, spaceAfter=0)
H1, H2 = _styles["Heading1"], _styles["Heading2"]


# --- PDF -------------------------------------------------------------------------------------


def _table(rows: list[list[str]], widths_mm: list[int]) -> Table:
    table = Table(
        [[Paragraph(cell, CELL) for cell in row] for row in rows], colWidths=[w * mm for w in widths_mm]
    )
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf2")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return table


def _pdf(filename: str, title: str, pages: list[list]) -> None:
    """Each inner list is one page; explicit breaks keep page locators stable."""

    def furniture(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#8a1c1c"))
        canvas.drawString(20 * mm, 285 * mm, NOTICE)
        canvas.setFillColor(colors.black)
        canvas.drawString(20 * mm, 10 * mm, title)
        canvas.drawRightString(190 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    story = []
    for i, page in enumerate(pages):
        if i:
            story.append(PageBreak())
        for item in page:
            story.append(Paragraph(item, BODY) if isinstance(item, str) else item)

    doc = SimpleDocTemplate(
        str(OUT / filename),
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=22 * mm,
        bottomMargin=20 * mm,
        title=title,
        author="HydraFlow Manufacturing (fictional)",
        invariant=1,
    )
    doc.build(story, onFirstPage=furniture, onLaterPages=furniture)
    if doc.page != len(pages):
        raise RuntimeError(f"{filename}: expected {len(pages)} pages, rendered {doc.page}")


def h1(text: str) -> Paragraph:
    return Paragraph(text, H1)


def h2(text: str) -> Paragraph:
    return Paragraph(text, H2)


def steps(*items: str) -> list[Paragraph]:
    return [Paragraph(f"Step {i}. {text}", BODY) for i, text in enumerate(items, 1)]


def build_ecns() -> None:
    _pdf(
        "ECN-0241.pdf",
        "ECN-0241 Mechanical shaft seal revision change",
        [
            [
                h1("Engineering Change Notice ECN-0241"),
                _table(
                    [
                        ["Field", "Value"],
                        ["Title", "Mechanical shaft seal revision change"],
                        ["Product family", "PX-40 industrial coolant pump"],
                        ["Status", "APPROVED"],
                        ["Issued date", "2026-10-14"],
                        ["Effective date", "2026-11-01"],
                    ],
                    [45, 120],
                ),
                Spacer(1, 6 * mm),
                h2("1. Reason for change"),
                "Field returns showed early face wear on SEAL-204 Revision B at the higher shaft speed used "
                "from machine PX40-1600 onward. Revision C uses a harder seat material.",
            ],
            [
                h2("2. Affected items"),
                _table(
                    [
                        ["Item", "Part", "Previous revision", "New revision", "Serial range"],
                        ["1", "SEAL-204", "B", "C", "PX40-1600 onward"],
                    ],
                    [15, 35, 35, 35, 45],
                ),
                Spacer(1, 6 * mm),
                h2("3. Applicability"),
                "SEAL-204 Revision C supersedes Revision B for machines PX40-1600 onward.",
                "From the effective date, do not install SEAL-204 Revision B on machines PX40-1600 onward.",
                "Machines PX40-1599 and earlier continue to use SEAL-204 Revision B.",
                h2("4. Documentation impact"),
                "The service manual and parts catalog require review. Their update status is not tracked by "
                "this notice.",
            ],
        ],
    )
    _pdf(
        "ECN-0238.pdf",
        "ECN-0238 Impeller vane profile change",
        [
            [
                h1("Engineering Change Notice ECN-0238"),
                _table(
                    [
                        ["Field", "Value"],
                        ["Title", "Impeller vane profile change"],
                        ["Product family", "PX-40 industrial coolant pump"],
                        ["Status", "APPROVED"],
                        ["Issued date", "2026-03-02"],
                        ["Effective date", "2026-04-01"],
                    ],
                    [45, 120],
                ),
                Spacer(1, 6 * mm),
                h2("1. Reason for change"),
                "A revised vane profile reduces cavitation noise. Machines from PX40-1500 onward were built "
                "with the new impeller and are not covered by this retrofit notice.",
            ],
            [
                h2("2. Affected items"),
                _table(
                    [
                        ["Item", "Part", "Previous revision", "New revision", "Serial range"],
                        ["1", "IMP-310", "A", "B", "PX40-1200 to PX40-1499"],
                    ],
                    [15, 35, 35, 35, 45],
                ),
                Spacer(1, 6 * mm),
                h2("3. Applicability"),
                "IMP-310 Revision B supersedes Revision A for machines PX40-1200 to PX40-1499 inclusive.",
                "Machines PX40-1320 to PX40-1324 are excluded because they use a special casing.",
            ],
        ],
    )


def build_manuals() -> None:
    lubrication = [
        h2("3. Lubricating the motor bearing"),
        "Procedure SP-03. Interval: every 2000 operating hours.",
        *steps(
            "Isolate the pump from the electrical supply and lock out the isolator.",
            "Remove the grease port cap above bearing BRG-620 Revision A.",
            "Apply 8 g of the approved grease and refit the cap.",
        ),
    ]

    def cover(revision: str, status: str, issued: str, history: list[list[str]]) -> list:
        return [
            h1("PX-40 Service Manual"),
            _table(
                [
                    ["Field", "Value"],
                    ["Product family", "PX-40 industrial coolant pump"],
                    ["Manual revision", revision],
                    ["Status", status],
                    ["Issued date", issued],
                ],
                [45, 120],
            ),
            Spacer(1, 6 * mm),
            h2("1. Revision history"),
            _table([["Revision", "Issued", "Summary"], *history], [25, 30, 110]),
        ]

    safety = [
        h2("2. Before you start"),
        "Record the machine serial number from the nameplate. PX-40 serial numbers have the form PX40- "
        "followed by four digits.",
        "Only trained personnel may open the pump casing.",
    ]
    r1 = ["Revision 1", "2025-02-10", "First issue."]
    r2 = ["Revision 2", "2026-05-04", "Updated seal and impeller references. Supersedes Revision 1."]

    _pdf(
        "PX40-service-manual-r1.pdf",
        "PX-40 Service Manual Revision 1",
        [
            cover("Revision 1", "SUPERSEDED", "2025-02-10", [r1]),
            safety,
            lubrication,
            [
                h2("4. Replacing the shaft seal"),
                "Procedure SP-04.",
                *steps(
                    "Drain the pump and remove the casing screws.",
                    "Withdraw the seal head assembly ASM-400 and remove the old seal.",
                    "Install SEAL-204 Revision A with the carbon face towards the impeller.",
                    "Refit the casing and check for leaks.",
                ),
            ],
        ],
    )
    _pdf(
        "PX40-service-manual-r2.pdf",
        "PX-40 Service Manual Revision 2",
        [
            cover("Revision 2", "RELEASED", "2026-05-04", [r1, r2]),
            safety,
            lubrication,
            [
                h2("4. Replacing the shaft seal"),
                "Procedure SP-04. Applies to all PX-40 machines.",
                *steps(
                    "Drain the pump and remove the six SCR-825 casing screws.",
                    "Withdraw the seal head assembly ASM-400 and remove the old seal.",
                    "Install SEAL-204 Revision B with the carbon face towards the impeller.",
                    "Fit two new ORG-052 O-rings. ORG-052 is fitted from machine PX40-1300 onward.",
                    "Refit the casing, tighten the casing screws to 24 Nm and check for leaks.",
                ),
            ],
            [
                h2("5. Replacing the impeller"),
                "Procedure SP-05. Applies to machines PX40-1200 onward.",
                *steps(
                    "Complete steps 1 and 2 of procedure SP-04.",
                    "Remove the impeller nut and withdraw the impeller.",
                    "Install IMP-310 Revision B and refit the impeller nut.",
                    "Complete procedure SP-04 from step 3.",
                ),
            ],
        ],
    )
    _pdf(
        "PX40-service-manual-r3-draft.pdf",
        "PX-40 Service Manual Revision 3 DRAFT",
        [
            cover(
                "Revision 3",
                "DRAFT - NOT RELEASED FOR SERVICE USE",
                "Not issued (draft dated 2026-12-07)",
                [r1, r2, ["Revision 3", "Draft", "Proposed seal update for ECN-0241. Under review."]],
            ),
            [
                h2("4. Replacing the shaft seal"),
                "Procedure SP-04. Draft text, subject to engineering approval.",
                *steps(
                    "Drain the pump and remove the casing screws.",
                    "Withdraw the seal head assembly ASM-400 and remove the old seal.",
                    "Install SEAL-204 Revision C on machines PX40-1600 onward.",
                    "Refit the casing and check for leaks.",
                ),
            ],
        ],
    )


# --- Spreadsheets ----------------------------------------------------------------------------


def _csv(filename: str, header: list[str], rows: list[list]) -> None:
    with (OUT / filename).open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow([*header, "data_notice"])
        writer.writerows([*row, "FICTIONAL DEMO DATA"] for row in rows)


def _xlsx(filename: str, sheet: str, title: str, header: list[str], rows: list[list]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append([NOTICE])
    ws.append([title])
    ws.append(header)
    for row in rows:
        ws.append(row)
    ws["A1"].font = Font(color="8A1C1C", bold=True)
    for cell in ws[3]:
        cell.font = Font(bold=True)
    for column, width in zip("ABCDEFG", (14, 30, 12, 12, 16, 16, 40), strict=False):
        ws.column_dimensions[column].width = width
    ws.freeze_panes = "A4"
    raw = io.BytesIO()
    wb.save(raw)

    # The archive records the current time and the operating system. Pin both, so that the checksums are the
    # same everywhere.
    with zipfile.ZipFile(raw) as src, zipfile.ZipFile(OUT / filename, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "docProps/core.xml":
                data = re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b"2026-01-01T00:00:00Z", data)
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 0
            dst.writestr(info, data, zipfile.ZIP_DEFLATED)


def build_spreadsheets() -> None:
    _csv(
        "part-master-2026-11.csv",
        ["part_number", "description", "revision", "lifecycle_status", "valid_from", "valid_to",
         "supersedes_revision"],
        [
            ["PMP-040", "PX-40 pump unit", "A", "RELEASED", "2025-01-15", "", ""],
            ["ASM-400", "Seal head assembly", "A", "RELEASED", "2025-01-15", "", ""],
            ["CAS-010", "Pump casing", "A", "RELEASED", "2025-01-15", "", ""],
            ["SEAL-204", "Mechanical shaft seal", "A", "OBSOLETE", "2025-01-15", "2025-08-01", ""],
            ["SEAL-204", "Mechanical shaft seal", "B", "RESTRICTED", "2025-08-01", "", "A"],
            ["SEAL-204", "Mechanical shaft seal", "C", "RELEASED", "2026-11-01", "", "B"],
            ["SEAL-210", "Motor-side lip seal", "A", "RELEASED", "2025-01-15", "", ""],
            ["IMP-310", "Impeller", "A", "RESTRICTED", "2025-01-15", "", ""],
            ["IMP-310", "Impeller", "B", "RELEASED", "2026-04-01", "", "A"],
            ["SHFT-150", "Pump shaft", "A", "RELEASED", "2025-01-15", "", ""],
            ["BRG-620", "Motor ball bearing", "A", "RELEASED", "2025-01-15", "", ""],
            ["GSKT-118", "Casing gasket", "P2", "OBSOLETE", "2025-01-15", "2025-03-01", ""],
            ["GSKT-118", "Casing gasket", "A", "RELEASED", "2025-03-01", "", "P2"],
            ["ORG-052", "Seat O-ring", "A", "RELEASED", "2025-01-15", "", ""],
            ["COUP-115", "Shaft coupling", "02", "OBSOLETE", "2025-01-15", "2026-07-01", ""],
            ["COUP-115", "Shaft coupling", "A1", "RELEASED", "2026-07-01", "", "02"],
            ["SCR-825", "Casing screw M8 x 25", "A", "RELEASED", "2025-01-15", "", ""],
            ["FLT-090", "Inlet strainer", "A", "RELEASED", "2025-01-15", "", ""],
            ["FLT-090", "Inlet strainer", "B", "IN_REVIEW", "", "", "A"],
        ],
    )  # fmt: skip

    def bom(seal_revision: str, seal_from: str) -> list[list]:
        return [
            ["PMP-040", "A", 10, "CAS-010", "A", 1, "PX40-1000"],
            ["PMP-040", "A", 20, "ASM-400", "A", 1, "PX40-1000"],
            ["PMP-040", "A", 30, "IMP-310", "B", 1, "PX40-1200"],
            ["PMP-040", "A", 40, "SHFT-150", "A", 1, "PX40-1000"],
            ["PMP-040", "A", 50, "BRG-620", "A", 2, "PX40-1000"],
            ["PMP-040", "A", 60, "GSKT-118", "A", 1, "PX40-1000"],
            ["PMP-040", "A", 70, "COUP-115", "02", 1, "PX40-1000"],
            ["PMP-040", "A", 80, "SCR-825", "A", 8, "PX40-1000"],
            ["PMP-040", "A", 90, "FLT-090", "A", 1, "PX40-1000"],
            ["ASM-400", "A", 10, "SEAL-204", seal_revision, 1, seal_from],
            ["ASM-400", "A", 20, "SEAL-210", "A", 1, "PX40-1000"],
            ["ASM-400", "A", 30, "ORG-052", "A", 2, "PX40-1200"],
        ]

    bom_header = ["parent_part", "parent_revision", "item_ref", "child_part", "child_revision", "quantity",
                  "serial_from"]  # fmt: skip
    _csv("PX40-bom-2026-09.csv", bom_header, bom("B", "PX40-1000"))
    _csv("PX40-bom-2026-11.csv", bom_header, bom("C", "PX40-1600"))

    def catalog(seal: str, impeller: str, strainer: str) -> list[list]:
        return [
            ["CAS-010", "Pump casing", "A", 1, "PX40-1000", None],
            ["ASM-400", "Seal head assembly", "A", 1, "PX40-1000", None],
            ["SEAL-204", "Mechanical shaft seal", seal, 1, "PX40-1000", None],
            ["SEAL-210", "Motor-side lip seal", "A", 1, "PX40-1000", None],
            ["IMP-310", "Impeller", impeller, 1, "PX40-1200" if impeller == "B" else "PX40-1000", None],
            ["SHFT-150", "Pump shaft", "A", 1, "PX40-1000", None],
            ["BRG-620", "Motor ball bearing", "A", 2, "PX40-1000", None],
            ["GSKT-118", "Casing gasket", "A", 1, "PX40-1000", None],
            ["ORG-052", "Seat O-ring", "A", 2, "PX40-1200", None],
            ["COUP-115", "Shaft coupling", "02", 1, "PX40-1000", None],
            ["SCR-825", "Casing screw M8 x 25", "A", 8, "PX40-1000", None],
            ["FLT-090", "Inlet strainer", strainer, 1, "PX40-1000", None],
        ]

    catalog_header = ["part_number", "description", "revision", "quantity", "serial_from", "serial_to"]
    _xlsx("PX40-parts-catalog-r3.xlsx", "PX-40", "PX-40 Parts Catalog Revision 3 - issued 2026-01-15",
          catalog_header, catalog("B", "A", "A"))  # fmt: skip
    _xlsx("PX40-parts-catalog-r4.xlsx", "PX-40", "PX-40 Parts Catalog Revision 4 - issued 2026-06-20",
          catalog_header, catalog("B", "B", "B"))  # fmt: skip

    machines = [
        ("PX40-1050", "2025-02-20", "Plant North"), ("PX40-1199", "2025-05-12", "Plant North"),
        ("PX40-1200", "2025-05-14", "Plant East"), ("PX40-1250", "2025-06-10", "Plant East"),
        ("PX40-1321", "2025-08-05", "Plant East"), ("PX40-1410", "2025-10-01", "Plant South"),
        ("PX40-1499", "2025-12-11", "Plant South"), ("PX40-1500", "2026-01-08", "Plant South"),
        ("PX40-1550", "2026-02-17", "Plant West"), ("PX40-1599", "2026-04-22", "Plant West"),
        ("PX40-1600", "2026-04-24", "Plant West"), ("PX40-1601", "2026-04-27", "Plant West"),
        ("PX40-1642", "2026-06-03", "Plant North"), ("PX40-1700", "2026-08-19", "Plant North"),
        ("PX40-1810", "2026-11-16", "Plant East"),
    ]  # fmt: skip
    _csv(
        "PX40-machine-register.csv",
        ["machine_serial", "product_family", "build_date", "site"],
        [[serial, "PX-40", built, site] for serial, built, site in machines],
    )


def build_corrected() -> None:
    """The manual and catalog as they should be after ECN-0241. Publishing both settles most conflicts."""
    history = [
        ["Revision 2", "2026-05-04", "Updated seal and impeller references. Supersedes Revision 1."],
        ["Revision 3", "2026-12-20", "Follows ECN-0241. Corrects the screw count and the O-ring range."],
    ]
    cover = [
        ["Field", "Value"],
        ["Product family", "PX-40 industrial coolant pump"],
        ["Manual revision", "Revision 3"],
        ["Status", "RELEASED"],
        ["Issued date", "2026-12-20"],
    ]
    _pdf(
        "PX40-service-manual-r3.pdf",
        "PX-40 Service Manual Revision 3",
        [
            [
                h1("PX-40 Service Manual"),
                _table(cover, [45, 120]),
                Spacer(1, 6 * mm),
                h2("1. Revision history"),
                _table([["Revision", "Issued", "Summary"], *history], [25, 30, 110]),
            ],
            [
                h2("3. Lubricating the motor bearing"),
                "Procedure SP-03. Interval: every 2000 operating hours.",
                *steps(
                    "Isolate the pump from the electrical supply and lock out the isolator.",
                    "Remove the grease port cap above bearing BRG-620 Revision A.",
                    "Apply 8 g of the approved grease and refit the cap.",
                ),
            ],
            [
                h2("4. Replacing the shaft seal"),
                "Procedure SP-04. Applies to all PX-40 machines.",
                *steps(
                    "Drain the pump and remove the eight SCR-825 casing screws.",
                    "Withdraw the seal head assembly ASM-400 and remove the old seal.",
                    "Install SEAL-204 Revision C on machines PX40-1600 onward.",
                    "Fit two new ORG-052 O-rings. ORG-052 is fitted from machine PX40-1200 onward.",
                    "Refit the casing, tighten the casing screws to 24 Nm and check for leaks.",
                ),
            ],
            [
                h2("5. Replacing the impeller"),
                "Procedure SP-05. Applies to machines PX40-1200 onward.",
                *steps(
                    "Complete steps 1 and 2 of procedure SP-04.",
                    "Remove the impeller nut and withdraw the impeller.",
                    "Install IMP-310 Revision B and refit the impeller nut.",
                    "Complete procedure SP-04 from step 3.",
                ),
            ],
        ],
    )
    _xlsx(
        "PX40-parts-catalog-r5.xlsx",
        "PX-40",
        "PX-40 Parts Catalog Revision 5 - issued 2026-12-20",
        ["part_number", "description", "revision", "quantity", "serial_from", "serial_to"],
        [
            ["CAS-010", "Pump casing", "A", 1, "PX40-1000", None],
            ["ASM-400", "Seal head assembly", "A", 1, "PX40-1000", None],
            ["SEAL-204", "Mechanical shaft seal", "B", 1, "PX40-1000", "PX40-1599"],
            ["SEAL-204", "Mechanical shaft seal", "C", 1, "PX40-1600", None],
            ["SEAL-210", "Motor-side lip seal", "A", 1, "PX40-1000", None],
            ["IMP-310", "Impeller", "B", 1, "PX40-1200", None],
            ["SHFT-150", "Pump shaft", "A", 1, "PX40-1000", None],
            ["BRG-620", "Motor ball bearing", "A", 2, "PX40-1000", None],
            ["GSKT-118", "Casing gasket", "A", 1, "PX40-1000", None],
            ["ORG-052", "Seat O-ring", "A", 2, "PX40-1200", None],
            ["COUP-115", "Shaft coupling", "A1", 1, "PX40-1000", None],
            ["SCR-825", "Casing screw M8 x 25", "A", 8, "PX40-1000", None],
            ["FLT-090", "Inlet strainer", "A", 1, "PX40-1000", None],
        ],
    )


def build_drafts() -> None:
    """A planned change that is not ready: the part master has not released the new revision."""
    cover = [
        ["Field", "Value"],
        ["Title", "Inlet strainer mesh change"],
        ["Product family", "PX-40 industrial coolant pump"],
        ["Status", "DRAFT"],
        ["Issued date", "2026-12-28"],
        ["Effective date", "2027-02-01"],
    ]
    _pdf(
        "ECN-0262.pdf",
        "ECN-0262 Inlet strainer mesh change",
        [
            [
                h1("Engineering Change Notice ECN-0262"),
                _table(cover, [45, 120]),
                h2("1. Reason for change"),
                "A finer mesh keeps small particles out of the pump. It is planned for the latest machines.",
            ],
            [
                h2("2. Affected items"),
                _table(
                    [
                        ["Item", "Part", "Previous revision", "New revision", "Serial range"],
                        ["1", "FLT-090", "A", "B", "PX40-1700 onward"],
                    ],
                    [15, 35, 35, 35, 50],
                ),
                h2("3. Applicability"),
                "FLT-090 Revision B supersedes Revision A for machines PX40-1700 onward.",
                "Machines PX40-1699 and earlier continue to use FLT-090 Revision A.",
            ],
        ],
    )


def main() -> None:
    global OUT
    OUT.mkdir(exist_ok=True)
    build_ecns()
    build_manuals()
    build_spreadsheets()
    original, OUT = OUT, CORRECTED
    try:
        OUT.mkdir(exist_ok=True)
        build_corrected()
        OUT = DRAFTS
        OUT.mkdir(exist_ok=True)
        build_drafts()
    finally:
        OUT = original
    for path in [p for folder in (OUT, CORRECTED, DRAFTS) for p in sorted(folder.iterdir())]:
        print(path.name)


if __name__ == "__main__":
    main()
