"""Build engineering records from published claims.

The records are a view of the claims. They are always rebuilt as a whole, so they cannot drift from what is
published. Nothing is guessed: anything that does not fit together is a problem that stops the publication.
"""

from collections import Counter
from collections.abc import Iterable
from datetime import date
from typing import Any

from packages.contracts.enums import DocumentType, LifecycleStatus
from packages.domain import models as m
from packages.rules.facts import Family

# Children before parents, the order in which they can be deleted.
RECORD_MODELS = (
    m.ProcedurePartLink, m.ProcedureStep, m.Procedure, m.Machine, m.ChangeNoticeItem, m.SerialRange,
    m.ChangeNotice, m.BomItem, m.PartRevisionSupersession, m.PartRevision, m.Part,
)  # fmt: skip


class Problems(Exception):
    def __init__(self, messages: list[str]) -> None:
        super().__init__("; ".join(messages))
        self.messages = messages


class RecordBuilder:
    def __init__(
        self,
        tenant_id: str,
        families: Iterable[m.ProductFamily],
        documents: Iterable[m.Document],
        versions: Iterable[m.DocumentVersion],
        claims: Iterable[tuple[str, m.EvidenceClaim]],  # with the id of the version each belongs to
    ) -> None:
        self.tenant_id = tenant_id
        self.families = {f.code: f for f in families}
        self.types = {d.id: DocumentType(d.type) for d in documents}
        # Oldest first, so that later versions overwrite earlier ones where only the latest counts.
        self.versions = sorted(versions, key=lambda v: (v.issued_at or date.min, v.id))
        self.claims: dict[str, dict[str, list[m.EvidenceClaim]]] = {}
        for version_id, claim in claims:
            self.claims.setdefault(version_id, {}).setdefault(claim.predicate, []).append(claim)
        self.records: list[Any] = []
        self.problems: list[str] = []
        self.revisions: dict[tuple[str, str, str], str] = {}  # (family, part, revision) -> id
        self.parts: dict[tuple[str, str], str] = {}
        self._used: Counter[str] = Counter()

    def build(self) -> list[Any]:
        for step in (self._part_master, self._boms, self._catalogs, self._machines, self._notices,
                     self._procedures):  # fmt: skip
            step()
        if self.problems:
            raise Problems(list(dict.fromkeys(self.problems)))
        return self.records

    # --- helpers -----------------------------------------------------------------------------------

    def _add(self, model: type, id: str, **values: Any) -> str:
        self._used[id] += 1
        if self._used[id] > 1:
            id = f"{id}_{self._used[id]}"
        self.records.append(model(tenant_id=self.tenant_id, id=id, **values))
        return id

    def _of(self, kind: DocumentType) -> Iterable[tuple[m.DocumentVersion, m.ProductFamily, dict]]:
        for version in self.versions:
            if self.types[version.document_id] is kind and (family := self._family(version)):
                yield version, family, self.claims.get(version.id, {})

    def _family(self, version: m.DocumentVersion) -> m.ProductFamily | None:
        """From the document itself, else from its serials, else the only family there is."""
        if version.product_family:
            if version.product_family not in self.families:
                self.problems.append(f"Product family {version.product_family} is not configured.")
            return self.families.get(version.product_family)
        serials = [
            value
            for claims in self.claims.get(version.id, {}).values()
            for c in claims
            for value in (c.object.get("serial_from"), c.subject_key if c.subject_type == "MACHINE" else None)
            if value
        ]
        possible = [
            f
            for f in self.families.values()
            if all(Family(f.code, f.serial_pattern).parse(s) is not None for s in serials)
        ]
        if len(possible) == 1:
            return possible[0]
        self.problems.append(f"The product family of {version.filename} is unclear. State it and reprocess.")
        return None

    def _part(self, family: m.ProductFamily, number: str, where: str) -> str | None:
        found = self.parts.get((family.code, number))
        if found is None:
            self.problems.append(f"{where} names part {number}, which is not in a published part master.")
        return found

    def _revision(self, family: m.ProductFamily, number: str, code: str, where: str) -> str | None:
        found = self.revisions.get((family.code, number, code))
        if found is None:
            self.problems.append(
                f"{where} names {number} revision {code}, which is not in a published part master."
            )
        return found

    def _serial(self, family: m.ProductFamily, serial: str | None, where: str) -> str | None:
        if serial is not None and Family(family.code, family.serial_pattern).parse(serial) is None:
            self.problems.append(f"{where} uses {serial}, which is not a valid {family.code} serial.")
        return serial

    def _prefix(self, family: m.ProductFamily) -> str:
        """Part numbers and serials may repeat across families, so extra families get their own ids."""
        return "" if len(self.families) == 1 else f"{family.code}_"

    # --- one kind of document at a time ----------------------------------------------------------------

    def _part_master(self) -> None:
        rows: dict[tuple[str, str, str], m.EvidenceClaim] = {}
        for version, family, claims in self._of(DocumentType.PART_MASTER):
            for claim in claims.get("HAS_REVISION", []):
                key = (family.code, claim.subject_key, claim.object["revision"])
                if key in rows and rows[key].page_id == claim.page_id:
                    self.problems.append(f"{version.filename} lists {key[1]} revision {key[2]} twice.")
                rows[key] = claim
        for (code, number, _), claim in rows.items():
            family = self.families[code]
            if (code, number) not in self.parts:
                self.parts[code, number] = self._add(
                    m.Part, f"part_{self._prefix(family)}{number}", product_family_id=family.id,
                    part_number=number, description=claim.object.get("description", ""),
                )  # fmt: skip
        for (code, number, revision), claim in rows.items():
            o = claim.object
            self.revisions[code, number, revision] = self._add(
                m.PartRevision,
                f"rev_{self._prefix(self.families[code])}{number}_{revision}",
                part_id=self.parts[code, number],
                revision_code=revision,
                lifecycle_status=o["lifecycle_status"],
                valid_from=_day(o.get("valid_from")),
                valid_to=_day(o.get("valid_to")),
                evidence_id=claim.id,
            )
        for (code, number, revision), claim in rows.items():
            previous = claim.object.get("supersedes_revision")
            # A revision still in review only proposes to replace its predecessor.
            if previous and claim.object["lifecycle_status"] != LifecycleStatus.IN_REVIEW:
                self._supersession(self.families[code], number, revision, previous, claim)

    def _supersession(
        self, family: m.ProductFamily, number: str, new: str, previous: str, claim: m.EvidenceClaim
    ) -> tuple[str | None, str | None]:
        new_id = self._revision(family, number, new, "A supersession")
        previous_id = self._revision(family, number, previous, "A supersession")
        if new_id == previous_id:
            self.problems.append(f"{number} revision {new} is said to replace itself.")
        elif new_id and previous_id:
            self._add(
                m.PartRevisionSupersession,
                f"sup_{self._prefix(family)}{number}_{new}_{claim.id}",
                new_revision_id=new_id,
                previous_revision_id=previous_id,
                evidence_id=claim.id,
            )
        return new_id, previous_id

    def _boms(self) -> None:
        for version, family, claims in self._of(DocumentType.BOM_EXPORT):
            for position, claim in enumerate(claims.get("BOM_LISTS_REVISION", []), 1):
                o, where = claim.object, version.filename
                parent = self._revision(family, o["parent_part"], o["parent_revision"], where)
                child = self._revision(family, claim.subject_key, o["child_revision"], where)
                if "serial_from" not in o:
                    self.problems.append(f"{where} gives no starting serial for {claim.subject_key}.")
                elif parent and child:
                    self._add(
                        m.BomItem,
                        f"bi_{_key(version)}_{claim.subject_key}",
                        document_version_id=version.id,
                        parent_revision_id=parent,
                        child_revision_id=child,
                        item_ref=o.get("item_ref", position),
                        quantity=o["quantity"],
                        serial_from=self._serial(family, o["serial_from"], where),
                        evidence_id=claim.id,
                    )

    def _catalogs(self) -> None:
        """Catalog rows stay claims, but what they name must exist."""
        for version, family, claims in self._of(DocumentType.PARTS_CATALOG):
            for claim in claims.get("CATALOG_LISTS_REVISION", []):
                self._revision(family, claim.subject_key, claim.object["revision"], version.filename)
                for name in ("serial_from", "serial_to"):
                    self._serial(family, claim.object.get(name), version.filename)

    def _machines(self) -> None:
        rows = {}
        for version, _, claims in self._of(DocumentType.MACHINE_REGISTER):
            for claim in claims.get("REGISTERED_AS", []):
                family = self.families.get(claim.object["product_family"])
                if family is None:
                    self.problems.append(
                        f"Product family {claim.object['product_family']} is not configured."
                    )
                else:
                    self._serial(family, claim.subject_key, version.filename)
                    rows[family.code, claim.subject_key] = (family, claim)
        for (_, serial), (family, claim) in rows.items():
            self._add(
                m.Machine,
                f"mc_{self._prefix(family)}{serial}",
                product_family_id=family.id,
                serial=serial,
                build_date=date.fromisoformat(claim.object["build_date"]),
                site=claim.object.get("site", ""),
                evidence_id=claim.id,
            )

    def _notices(self) -> None:
        latest = {}
        for version, family, claims in self._of(DocumentType.ENGINEERING_CHANGE_NOTICE):
            for status in claims.get("HAS_STATUS", []):
                latest[status.subject_key] = (version, family, claims, status.object["status"])
        for ref, (version, family, claims, status) in latest.items():
            effective = [c.object["effective_date"] for c in claims.get("EFFECTIVE_FROM", [])]
            notice_id = self._add(
                m.ChangeNotice,
                f"cn_{ref}",
                document_version_id=version.id,
                product_family_id=family.id,
                change_ref=ref,
                status=status,
                effective_date=_day(effective[0]) if effective else None,
            )
            items = claims.get("SUPERSEDES_REVISION", [])
            for part, count in Counter(c.subject_key for c in items).items():
                if count > 1:
                    self.problems.append(f"{ref} contradicts itself about {part}.")
            exclusions = [
                [self._serial(family, c.object[k], ref) for k in ("serial_from", "serial_to")]
                for c in claims.get("EXCLUDES_SERIALS", [])
            ]
            for number, claim in enumerate(items, 1):
                o = claim.object
                new, previous = self._supersession(
                    family, claim.subject_key, o["revision"], o["previous_revision"], claim
                )
                if not (new and previous):
                    continue
                serials = self._add(
                    m.SerialRange,
                    f"sr_{ref}_{number}",
                    product_family_id=family.id,
                    start_value=self._serial(family, o["serial_from"], ref),
                    end_value=self._serial(family, o.get("serial_to"), ref),
                    exclusions=exclusions,
                )
                self._add(
                    m.ChangeNoticeItem,
                    f"cni_{ref}_{number}",
                    change_notice_id=notice_id,
                    item_no=number,
                    previous_revision_id=previous,
                    new_revision_id=new,
                    serial_range_id=serials,
                    evidence_id=claim.id,
                )
            for claim in claims.get("RETAINS_REVISION", []) + claims.get("PROHIBITS_REVISION", []):
                self._revision(family, claim.subject_key, claim.object["revision"], ref)

    def _procedures(self) -> None:
        for version, family, claims in self._of(DocumentType.SERVICE_MANUAL):
            titles = {c.subject_key: c.object["title"] for c in claims.get("HAS_TITLE", [])}
            steps: dict[tuple[str, int], str] = {}
            procedures: dict[str, str] = {}
            for claim in claims.get("APPLIES_TO", []):
                self._serial(family, claim.object.get("serial_from"), version.filename)
            for claim in claims.get("HAS_STEP", []):
                ref, number = claim.subject_key, claim.object["step_no"]
                if (ref, number) in steps:
                    self.problems.append(f"{version.filename} has two versions of {ref} step {number}.")
                    continue
                if ref not in procedures:
                    procedures[ref] = self._add(
                        m.Procedure, f"proc_{_key(version)}_{ref}", document_version_id=version.id,
                        procedure_ref=ref, title=titles.get(ref, ref),
                    )  # fmt: skip
                steps[ref, number] = self._add(
                    m.ProcedureStep, f"{procedures[ref]}_s{number}", procedure_id=procedures[ref],
                    step_no=number, instruction_text=claim.object["text"], evidence_id=claim.id,
                )  # fmt: skip
            for claim in claims.get("USES_PART", []):
                o = claim.object
                where = f"{version.filename}, {claim.subject_key} step {o['step_no']},"
                part = self._part(family, o["part"], where)
                revision = (
                    self._revision(family, o["part"], o["revision"], where) if "revision" in o else None
                )
                if part is None:
                    continue
                step = steps.get((claim.subject_key, o["step_no"]))
                if step is None:
                    self.problems.append(f"{where} uses a part, but the step itself was not read.")
                    continue
                self._add(
                    m.ProcedurePartLink,
                    f"ppl_{step}_{o['part']}",
                    procedure_step_id=step,
                    part_id=part,
                    part_revision_id=revision,
                    relation_type=o["relation"],
                    stated_quantity=o.get("quantity"),
                    stated_serial_from=self._serial(family, o.get("serial_from"), where),
                )


def _key(version: m.DocumentVersion) -> str:
    return version.id.removeprefix("dv_")


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None
