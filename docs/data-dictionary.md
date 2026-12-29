# Data dictionary

## Glossary

| Term | Meaning here |
|---|---|
| Part | A stable identity such as SEAL-204, independent of revision |
| Part revision | One issue of a part, such as SEAL-204 Revision B. The code is an opaque label |
| Supersession | One source's statement that a revision replaces another |
| ECN | Engineering change notice: which revision changes, for which serials, from which date |
| Serial applicability | Whether a notice covers a given machine on a given date |
| BOM | Bill of materials: the components of an assembly |
| Evidence claim | One fact with its exact quote and its page, or its sheet and row |
| Authority class | The kind of source, used to order evidence (see D1 in [decisions.md](decisions.md)) |
| Abstention | Declining to answer and saying what is missing |

Part lifecycle: `IN_REVIEW` (proposed), `RELEASED`, `RESTRICTED` (still valid for some machines), `OBSOLETE`.

## Tables

Defined in `packages/domain/models.py`.

| Area | Tables |
|---|---|
| Tenant | `tenants`, `product_families`, `users`, `memberships`, `api_tokens`, `audit_events` |
| Documents | `documents` → `document_versions` → `extraction_runs` → `document_pages` → `evidence_claims`, `evidence_chunks` |
| Parts | `parts` → `part_revisions`, `part_revision_supersessions`, `bom_items` |
| Changes | `change_notices` → `change_notice_items` → `serial_ranges` |
| Machines | `machines` |
| Service | `procedures` → `procedure_steps` → `procedure_part_links` |
| Investigations | `investigations` → `tool_events`, `review_cases`, `drafts` |
| Sent messages | `deliveries`: one per Slack draft, with its outcome |
| Disagreements | `discrepancies`: one per part and topic, open until the documents agree |
| Benchmark | `benchmark_runs` → `benchmark_results` |

Part revisions, supersessions, BOM items, notice items, machines and procedure steps all require an
`evidence_id`. Catalog rows are stored as evidence claims only, since the guide defines no catalog entity.

A review case may have an assignee. `audit_events` records who created, took, released and decided it.

## Processing states

| State | Meaning |
|---|---|
| `RECEIVED` | Stored and waiting for the worker |
| `READY` | Read without anything that needs checking |
| `REVIEW_REQUIRED` | Read, but at least one finding needs a person |
| `PROCESSING_ERROR` | Not read; the reason is in `error_code` |

A run is also either published or not. Only published runs feed the rules and search.

A run also keeps the corrections people made to the text of scanned pages, and `document_pages.pieces` holds that
text with its places.

Each run records its stages, its findings, which parts it could match and how it differs from the run before.

## Answers

| Status | Meaning |
|---|---|
| `CONFIRMED` | The evidence answers the question |
| `NOT_APPLICABLE` | The notice, part or revision does not apply to this machine or date |
| `REVIEW_REQUIRED` | Current documents disagree; a person must decide |
| `INSUFFICIENT_EVIDENCE` | Something is missing, and the answer says what |
| `PROCESSING_ERROR` | The investigation failed; the calls made so far are kept |

Review cases go from `PENDING`, or `NEEDS_INFO`, to `APPROVED` or `REJECTED`.

## Layouts the extractor reads

| Type | How it is recognised |
|---|---|
| Change notice | PDF titled "Engineering Change Notice", with a field table, an item table and an applicability section |
| Service manual | PDF titled "Service Manual", with "Procedure SP-nn." and "Step n." |
| Part master, catalog, BOM, machine register | CSV or XLSX with the matching column names; common alternatives such as "Part No." and "Qty" are accepted |

## Corpus `px40-corpus-1`

HydraFlow Manufacturing and everything it owns is fictional.

| Document | Versions |
|---|---|
| ECN-0241 (shaft seal, SEAL-204 B → C, from PX40-1600) | 1, effective 2026-11-01 |
| ECN-0238 (impeller, IMP-310 A → B, PX40-1200 to 1499 except 1320 to 1324) | 1, effective 2026-04-01 |
| Service manual | Revision 1 superseded, Revision 2 released, Revision 3 draft |
| Parts catalog | Revision 3 superseded, Revision 4 released |
| BOM export | 2026-09 superseded, 2026-11 current |
| Part master, machine register | 1 each: 13 parts with 19 revisions, 15 machines |

### Deliberate discrepancies

A test fails if the current documents disagree on a part's revision, quantity or starting serial anywhere
else.

| Part | Disagreement | Gold cases |
|---|---|---|
| SEAL-204 | ECN-0241 and BOM say C from PX40-1600; manual and catalog say B | CON-01 to 04, CON-10 |
| SCR-825 | Manual says six screws; BOM and catalog say eight | CON-05 |
| FLT-090 | Catalog lists B, which is still in review; BOM lists A | CON-06 |
| COUP-115 | BOM and catalog list 02, which is obsolete | CON-07 |
| ORG-052 | Manual starts at PX40-1300; BOM and catalog at PX40-1200 | CON-08 |
| IMP-310 | ECN-0238's exclusion is missing from the manual, BOM and catalog | CON-09 |
