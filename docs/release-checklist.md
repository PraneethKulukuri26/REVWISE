# Release checklist

The checklist of the technical guide (section 15) and the definition of done of the project report (section 13),
checked on 29 December 2026 against the code and tests, twice. The drawings in both documents match what was built.

## Done

| Requirement | How it was checked |
|---|---|
| All documents, parts, products and serials are fictional, and every file says so | `tests/unit/test_corpus.py`; notice in every file and in the page footer |
| No Metadome logo, design or endorsement | Neither appears in the interface or the sample documents |
| A fresh copy starts with Docker and the documented settings | Started from a copy without local files |
| The sample documents can be uploaded, and each step of the processing and its sources can be seen | `tests/integration/test_api.py`, browser demo |
| PX40-1642 gives "review required", with the ECN and the old manual as evidence | Benchmark, `test_agent.py`, browser demo |
| That question uses at least three tool calls, and the steps are shown | Browser demo, with Claude and with the rules. **Gemini 3.5 Flash-Lite needed only two** in one try, with the right answer |
| An independent MCP client can find and use the tools | `tests/integration/test_mcp.py` |
| Nothing is sent without a person, and drafts need an approved review | Only an administrator can send a Slack message, once (D58); `test_deliveries.py` |
| Every finding that states a fact leads to a valid source | 787 of 792 findings in the stored benchmark answers. The other five say that a number is unknown |
| Other tenants' documents, evidence, questions and reviews are out of reach | `test_api_safety.py`, `test_mcp.py`, `test_investigations_api.py` |
| Logs contain no question, serial, token or key | `test_the_log_names_the_work_but_not_its_contents` |
| Scanned pages are read, shown next to the picture, and count only after a person confirmed every value | `tests/unit/test_scans.py`, `test_scanned_documents.py`, tried in a browser |
| A misread line can be corrected; who, when, why and the earlier text are kept | `test_corrections.py`, tried in a browser |
| Instructions hidden in a document stay text | `test_instructions_hidden_in_a_document_are_only_text`; tried with Claude, see [evaluation.md](evaluation.md) |
| A model that follows them anyway gets nowhere: unknown tools are refused, and an answer the rules contradict is replaced | `test_bad_tool_calls_are_refused_and_recorded`, `test_a_model_that_insists_is_replaced_by_the_rules` |
| Uploads, re-reads, corrections, publishing, questions, reviews and drafts are in the audit trail | `test_investigations_api.py`, `test_publishing.py`, `test_corrections.py` |
| A question can be limited to chosen documents, but the choice cannot hide a disagreement | `test_facts_come_only_from_the_chosen_documents`, `test_choosing_documents_cannot_hide_a_conflict`, tried in a browser |
| Disagreements are found without a question, and close only when the documents agree (goes beyond both documents) | `test_discrepancies.py`, tried in a browser |
| A change notice can be checked before its release, without changing anything (goes beyond both documents) | `test_release_check.py`, tried in a browser |
| A failed or unclear question can be asked again or completed without typing it again | `app.test.tsx` |
| Another language model, reading only the raw files, gives the same status for 68 of 70 questions and the same facts for all 25 that state one | `second_reading.json`; the two others are marked for the reviewer |
| HTTPS, redirect and hidden developer pages | Tried with Caddy in front of the running application |
| Benchmark values come from real runs and name their versions | Stored per run; [benchmark-results.json](benchmark-results.json) |
| Licence: AGPL-3.0, which fits PyMuPDF and everything else included, with a link to the source in the interface | [LICENSE](../LICENSE), D61 |
| Limits are stated | [README](../README.md), [evaluation.md](evaluation.md) |

## Open before publishing

- [ ] A second person reviews the expected answers with `packages.evaluation.label_review` (D57). Two AI models
  have checked them so far, which does not count.
- [ ] Watch the recording in `docs/demo` once in full. It does not show scans, corrections or Gemini.
- [ ] Send one message to a real Slack channel. So far this was only tested against a stand-in.
- [ ] Put a demo online as described in [deployment.md](deployment.md).
- [ ] Run all models on one frozen version: `packages.evaluation.benchmark --compare claude-code gemini ollama rules`.
  Done: Gemini, the rules, and Claude's development questions. Open: 17 holdout questions for Claude, and Qwen.
- [ ] Decide whether the checks should catch Gemini's two unsafe answers (INS-07 and INS-10).
- [ ] Check Pillow again for a fixed version (CVE-2026-137940).

## Not built, or built differently

| The documents ask for | What exists |
|---|---|
| A model-based reading pass for unusual layouts | **Not built.** Such documents go to review |
| Correcting a wrongly read value by hand | For scans: their text can be corrected. For other files the document itself must be fixed (D51) |
| Limiting a question to selected documents | The choice limits where facts are looked up. Rules and conflicts always use all published documents (D53) |
| Typical answer time of at most 12 seconds | Met for the development questions: 10.7 seconds with Claude, through the Claude Code program, and 12.0 with Gemini. An earlier run with Claude took 13.3 |
| Measuring the start-up time of a local model separately | **Not measured** |
| Choosing columns by hand when a table is ambiguous | **Not built.** Common other names are recognised; ambiguous tables are refused with the reason |
| A selector for workspaces | **Not built.** An access token belongs to one workspace |
| Clarification inside the same investigation | The answer says what is missing, and one click opens the question again to add it. That starts a new investigation |
| Nine investigation states, such as PLANNING and GATHERING | Four states (`QUEUED`, `RUNNING`, `COMPLETED`, `FAILED`); the steps themselves are shown live |
| Tool errors RULE_UNKNOWN and CONFLICT_DETECTED | Not errors but results: "insufficient evidence" with what is missing, and "review required" with both sides |
| MCP resources besides tools | Tools only |
| Settings for the log level and the agent's limits | Fixed in the code (8 turns, 12 tool calls) |
| Product variants and site-specific setups | **Not built.** The sample data has none |
| Virus scan, identity provider, TLS | Virus scan and TLS come with the public setup ([deployment.md](deployment.md)). An identity provider is **not built** (D60) |
| Claude Agent SDK | Available with `MODEL_PROVIDER=claude-agent-sdk` (D56). The default is one loop of our own for all models (D30) |
| MinIO | Files on a local volume behind one replaceable class (D21) |
| HNSW index | Exact search, which cannot lose results to the tenant filter (D27) |
| Separate test folders for contract, security and evaluation | The same kinds of tests, in `tests/unit` and `tests/integration` |
