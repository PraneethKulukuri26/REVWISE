# Decisions

Where the two design PDFs contradict each other or leave a gap, this is what the project does.

## Settled in Gate 0

**D1. A contradiction is always sent to review, even when one source outranks the other.**
The guide (10.2) raises a conflict only if the authority policy cannot resolve it. Under that reading an
approved ECN would outrank the manual and the main demo would stop returning `REVIEW_REQUIRED`. Here,
authority rank decides the order in which sources are shown. It never hides a disagreement between current
documents. Superseded versions do not count as current. Drafts are never authoritative.

**D2. An unknown effective date gives `UNKNOWN`.**
The guide's text (4.3) says this, but its sample code (10.1) skips the date check when the date is missing
and can return `APPLICABLE`. The text wins. The one exception is a machine that the serial range already
rules out: that is `NOT_APPLICABLE` whatever the date turns out to be.

**D3. The rule result and the answer status are separate.**
- The rule result says whether a *change notice* covers a machine on a date.
- The answer status responds to the *question that was asked*.

Example: ECN-0241 does not apply to PX40-1500, and that is exactly why SEAL-204 Revision B may be used
there. The rule result is `NOT_APPLICABLE` and the answer is `CONFIRMED` (gold case SER-09).

**D4. A question about what one document says is answered from that document.**
"Which revision does the catalog list?" is `CONFIRMED` even if the catalog is out of date. "Which revision
should I fit?" compares all current documents.

**D5. Serials.** A serial must match its family's pattern in full; otherwise the result is `UNKNOWN`. It is
never trimmed, corrected or compared as text. Ranges include both ends.

**D6. Dates.** Effective dates are calendar dates in the tenant's timezone and include the day itself. Every
gold case fixes its own `as_of_date`, so results do not depend on when the benchmark runs.

**D7. Tenant isolation is enforced by Postgres.** Primary keys are `(tenant_id, id)` and every foreign key
includes `tenant_id`, so a row cannot point at another tenant's record. For reads, the API and worker switch to
a restricted database role, and row-level security hides every other tenant's rows even if a query forgets to
filter. That role cannot change or delete extracted pages or claims.

**D8. Checksum and source path are stored per document version**, not per document as in the guide's entity
table, because each version is a different file.

## Settled with the rules (`packages/rules`, `ruleset-1`)

**D9. The last valid day.** A revision's `valid_to` is the first day it is no longer valid, so one revision
can end and the next begin on the same date.

**D10. Which document version counts.** For each document, the latest version issued on or before the date in
question. Drafts and undated versions are shown for context but never used.

**D11. What counts as a disagreement about a revision.** Two current sources tell the reader to fit different
revisions on the same machine, or one says to fit a revision that another forbids. An applicable ECN forbids
the old revision, an explicit exclusion forbids the new one, and the part master forbids revisions that are
withdrawn, not yet valid or still in review.

**D12. Several notices for one part.** If A → B and B → C both apply, the answer is C. If notices split or form
a loop, the case goes to review.

**D13. No serial given.** The rules answer only if every covered machine would get the same answer. Otherwise
they ask for the serial.

**D14. Procedures include the procedures they call.** SP-05 (impeller) sends the technician back to SP-04
step 3, which fits the seal. So the seal conflict also blocks SP-05 on machines from PX40-1600.

## Settled in Gate 1

**D15. An upload does not change any answer until it is published.** Otherwise a new manual could replace the
version the rules know before its contents were available to them, and hide a conflict.

**D16. One upload is one document version.** Files with the same type and name, such as "PX-40 Service
Manual", are grouped as versions of one document. The same bytes are stored once per tenant. Different bytes
under an existing version label go to review.

**D17. The document wins over the uploader.** Details given at upload fill gaps, such as the issue date of a
CSV. If they contradict the document, the document's value is used and the difference is reported. The one
exception is the document type, which the uploader can set.

**D18. Nothing relevant is skipped silently.** An applicability statement, row or field that is not understood
becomes a finding. A claim whose quote cannot be found on its page is dropped and reported.

**D19. ECN facts are read twice.** The item table and the applicability text must agree. If they differ, or only
one is present, the claim goes to review.

**D20. A separate worker reads files.** The queue is a Postgres table, so no other service is needed. A file
that stops the worker three times is given up.

**D21. Files are kept on local disk** instead of the guide's MinIO. All access goes through one small class,
`packages/ingestion/storage.py`, which can be replaced for hosting.

## Settled in Gate 2

**D22. Publishing is a decision by an administrator** and is recorded with the person, time and reason. If the
document has open findings, a note is required. Some findings cannot be waved through, such as a notice that
contradicts itself. The caller names the reading they reviewed, so a newer one is never published unseen.

**D23. Engineering records are rebuilt from published claims every time.** Parts, notices, BOM items and
procedures are only a view of the claims, so publishing and withdrawing cannot leave them half updated. If the
published documents do not fit together, for example because a BOM names a part that no part master lists,
nothing changes and the reasons are returned.

**D24. A step tells the technician to fit a part only if it plainly says so.** "Do not", "instead of", "if" and
similar wording is flagged and never read as an instruction to fit.

**D25. Search combines three rankings:** exact identifiers, words, and meaning. A part together with its
revision counts as an identifier, because word search drops the "A" in "Revision A". Older versions and drafts
rank lower unless the question names them, and every result says whether it is current.

**D26. The embedding model runs locally:** BAAI/bge-small-en-v1.5, MIT licence, 65 MB, 384 dimensions. No
document text leaves the machine. Without the model, search still works on exact words and says so.

**D27. No approximate vector index.** The guide suggests HNSW, but it searches first and filters by tenant
afterwards, which can lose results. An exact scan is fast at this size. Revisit it for large collections.

## Settled in Gate 3

**D28. The model explains, the rules decide.** Every answer is checked in code before anyone sees it
(`packages/agent/answer.py`):
- A question about a machine needs a rule result for that machine.
- The status may be more cautious than the rules, never less.
- Every finding must cite evidence that a tool really returned, and may not name parts, serials or revisions
  that appear nowhere in the question or the results.

A rejected answer goes back to the model with the reasons. After three rejections, the rules' own result is used
and marked as such, or no answer is given.

**D29. Conflicts, evidence and warnings are added by code.** They come from the tools, not from what the model
chose to mention. If a document was published in spite of open findings, answers based on it say so.

**D30. One loop of our own for every model.** The guide suggests the Claude Agent SDK, but it runs its own loop,
which would make Claude and Qwen run under different conditions. Here all models use the same instructions,
tools, limits and checks. The agent calls its tools through a real MCP client and server. Since D56, the SDK can be
chosen as well.

**D31. The agent gets fewer tools than the MCP server offers.** It can read and open a pending review. It cannot
draft reports or notifications, and nothing in the system can send anything.

**D32. Two extra arguments.** `check_serial_applicability` also accepts a change notice or a procedure in place of
a part, because the guide has no other tool for those questions.

**D33. Ways to run it.**

| `MODEL_PROVIDER` | What answers |
|---|---|
| `anthropic` | Claude through the API. Default model: Claude Opus 5.6, which Anthropic only offers with 30-day data retention |
| `gemini` | Google Gemini through its API. Default model: Gemini 3.8 Flash, which also works with a free key |
| `ollama` | A local model such as Qwen |
| `rules` | No language model: only questions that name a part, notice or procedure. The default without a key |
| `claude-agent-sdk` | Claude through the Claude Agent SDK, with an API key (D56) |
| `claude-code` | The Claude Code program and its own sign-in, for the signed-in person's local testing. Never chosen automatically |

If nothing is chosen, a Claude key comes first, then a Gemini key, then the rules. A model never takes over for
another company's model, because the answers would not be comparable.

With the Claude API, a request declined by a safety filter may be answered by another Claude model. The answer always
records which model replied.

**D34. Investigations run in the worker** and are limited to 8 model turns, 12 tool calls and 5 minutes. The
user's rights are checked again when the work starts.

## Settled in Gates 4 to 6

**D35. "I cannot tell" is always allowed.** At first the checks forced "review required" whenever documents
disagreed. The benchmark showed that this was wrong for questions the documents do not cover, such as which seal
is fitted today. The disagreement is now added to such an answer instead.

**D36. The benchmark uses its own copy of the documents** and stores the versions of everything that influences a
result: questions, documents, instructions, tools, rules, checks and search model. The interface shows the latest
run of every model and states exactly where their versions differ.

**D37. Two question sets.** The 50 development cases were looked at while building the agent. The 20 holdout cases
were written afterwards, before any model had seen them. Grading uses fixed comparisons, never another model.

**D38. The web interface is served by the API**, so there is one address and no cross-site access. The access
token is kept in the browser tab and is gone when the tab closes. The interface hides what a role may not do, but
only the server enforces it.

**D39. One Docker image for all services**, run by a user without rights, on a read-only file system and without
Linux capabilities. Setup loads the demo data only into an empty database.

**D40. The database container runs with an init process.** Otherwise PostgreSQL is process 1 and inherits health
checks that were cut off on a busy computer. `pg_isready` ends with code 2, PostgreSQL takes that for a crash of
one of its own processes, restarts and drops every connection. This happened once during testing and was reproduced
in a separate container.

**D41. A model may only ask about names it has seen.** Serials, parts, notices and procedures in a tool call must
occur in the question or in an earlier result. Otherwise a made-up but valid serial would get a correct answer
about a machine nobody asked about.

**D42. A possible revision blocks a yes.** "The new C seal" probably means Revision C, but "Plant C" does not. So a
single letter or code next to a named part is not read as a revision, but nothing is confirmed until that revision
has been checked. Without a model, REVWISE asks back.

**D43. "Does not apply" always needs a rule result.** A model labels its own answer as a decision or a fact, and that
label must not decide which checks run. Every correct "does not apply" in the benchmark had a rule result.

**D44. Empty text means "not given".** Small models fill unused fields with "". This is handled where all tool calls
arrive, so no tool has to think of it. A required field stays required.

**D45. Ollama is asked once more after a crash.** It restarts its model by itself, for example when the graphics card
was full. There is no second attempt after a timeout, because the model is then too slow.

**D46. A review case is taken, not handed out.** Whoever may decide can take a case, take it over or give it back,
and each change is recorded. A decision does not require having taken the case.

**D47. The log is for operating, not for reading along.** Each line is one JSON object. It names the request, the
person's id, the outcome and the time, but no question, answer, serial or document text. Tenants appear as a hash.
Counts such as the share of answers with a source are part of the benchmark, not of the log.

**D48. Scans are read twice and confirmed by a person.** The recognition engine in PyMuPDF (Tesseract) confuses
characters, and it skips text without saying so. Therefore:
- Every scanned page is read at two sizes. Where the readings differ, a third, closer look decides, and the place is
  reported either way.
- Ink that belongs to no word is reported. So are names that look misread, such as SEAL-2O4, and any text in a
  procedure that is not a step.
- No value from a scan counts as certain. An administrator must confirm each one, and the server refuses to publish
  otherwise. The confirmed values are recorded with the person, and answers say that a scan was used.

**D49. An invisible text layer is not trusted.** Many scanners add one. It may differ from what people see on the
page, so a page that is one large picture is always read by REVWISE itself.

**D50. The language file is part of the project,** so nothing is downloaded while running: `eng.traineddata` from
`tessdata_fast` 4.1.0 (commit 65727574, Apache licence 2.0), in `packages/extraction/tessdata`.

**D51. A person corrects the text of a scan, not single facts.** Several facts can come from one line, such as a step
and the parts it names. If only one of them were changed, they would contradict each other. So the misread line is
corrected next to the picture, or a missing one is added, and all facts are worked out again.
- The file, what was read and every earlier reading are kept. The audit trail names the person, the reason and the
  text before and after.
- A correction applies only while the page still reads as it did when it was made. Otherwise it is reported and must
  be made again before publishing.
- Corrected values must be confirmed like all others, and answers say that parts were corrected. Values compared
  before and unchanged stay ticked while the page is open.
- Engineers may correct, but only an administrator can publish.

Text in other files is never misread, so it cannot be corrected here. If it is wrong, the document is wrong.

**D52. Gemini is connected without Google's library,** through one documented web address (`generateContent`), like
Ollama. Google recommends its newer Interactions API for new projects, but that one keeps conversations on Google's
side by default, and every model here gets the whole conversation from REVWISE. The key is sent in a header, never in
the address. Gemini gets the same instructions, tools, limits and checks as the other models.

**D53. Chosen documents limit the search, never the rules.** Whoever chooses only the service manual would otherwise
get a "yes" for a part that a change notice forbids. So:
- The search returns only the chosen documents, and a confirmed fact may cite nothing else. If they do not say it, the
  answer is "not enough evidence".
- Decisions about machines and the search for disagreements use all published documents, as always.
- Choosing documents counts as naming the source: "which revision does it list?" is answered from it, with a warning
  if others disagree (D4).
- The answer and the report name the chosen documents. If one is withdrawn before the work begins, the question fails
  with the reason.

**D54. Disagreements are found before anyone asks.** Both design documents only describe finding them during a
question. In practice the costly ones are those that nobody asked about.
- All parts are compared when a document is published or withdrawn, and once a day, because a change notice can take
  effect overnight.
- There is one entry per part and topic, not per document. So it keeps its owner, due date and note while the
  documents are corrected one after the other.
- Nobody can close an entry by hand. It closes when the documents agree, and a later disagreement is a new entry.
- "Look here first" names the documents that contradict the highest-ranked source. This is not a verdict: as
  everywhere, the rank orders and never decides (D1).

**D55. A change can be checked before its release.** The page of a change notice that is not in force yet shows what
would no longer be right if it were released exactly as written.
- It is a dry run in memory. The same code that publishing uses builds the records from the published documents plus
  the notice. Nothing is stored, and the notice does not have to be published.
- The notice is treated as approved and in force on its effective date, or today if that date is past or missing.
- Here the notice is the measure, not the rank of the sources (D1): the question is what has to follow it. The page
  therefore lists the contradicting documents as work to do and gives no verdict on who is right today.
- If the notice names something that no part master contains, nothing can be calculated. The page says what is missing.
- "All documents already fit" means that no document contradicts the notice. A document that does not mention the
  part cannot be found this way.

**D56. The Claude Agent SDK as a second way to run Claude.** The SDK runs the conversation; REVWISE keeps control.
- Every call goes through an MCP server into the same code as for the other models. Limits, refusals, stored steps and
  the checks of the answer are therefore identical. If the SDK stops without an accepted answer, the rules answer.
- The program behind the SDK has none of its own tools, so it cannot read files, run commands or go online by itself.
  It works in an empty folder, loads no personal settings, and other keys and the database address are blanked.
- It needs an API key and then uses a home folder of its own. `CLAUDE_AGENT_OWN_SIGN_IN=1` uses the sign-in of the
  person at the computer instead, for their own testing only: Anthropic does not allow that in products.
- It is optional (`uv sync --extra agent-sdk`), because it adds about 160 MB. The own loop stays the default.
- One difference remains: the time limit for a single model reply applies only to our own loop. The limit for the
  whole investigation applies to both.

**D57. Expected answers are reviewed by a person and then sealed.** The reviewer answers from the files first and sees
the expected answers only afterwards. Freezing needs a "yes" for all 70 and stores a checksum. If a label changes later,
loading the set fails until it is reviewed again. A second reading by a language model marks questions for a closer
look. It never changes a label and does not count as the review.

**D58. One message channel, and only a person can use it.** Until now nothing could be sent. For Slack this is relaxed
as little as possible:
- There is a message only for an approved review case, and it is stored before anyone can send it.
- Only an administrator can send it, after seeing the exact text. The agent and the MCP server cannot reach it.
- It goes to the one address the operator set, and only if that is one of Slack's own.
- A draft is sent once. If Slack did not answer clearly, REVWISE says so and asks to look in the channel first.
- Text from documents cannot call people or channels.

**D59. Uploads are refused if the virus scanner is down.** Without `CLAMAV_ADDRESS` there is no scan, which is fine for
local work. Once it is set, no answer means no upload.

**D60. Personal, expiring access tokens for a controlled demo.** They are random, stored only as a hash, and can be
revoked. Single sign-on needs a choice of provider and is left for real use.

**D61. REVWISE is licensed under AGPL-3.0.** PyMuPDF is free only under this licence; the alternative is a commercial
licence from its maker. It also covers use over a network, so the interface links to the source code. Whoever runs a
changed version must point that link (`SOURCE` in `apps/web/src/App.tsx`) to their own source.

## Known and accepted

- **Pillow CVE-2026-137940.** No fixed version existed on 29 December 2026. Pillow is installed only because the
  search model's library needs it. REVWISE never opens an image with it: pages are rendered by PyMuPDF. The error is in
  `ImageMath`, which is not used. It was the only known problem in 81 Python packages, and there was none in the web
  packages.

## Proposed for later

- **Reading unfamiliar layouts.** Extraction uses fixed patterns. A model-based pass can be added once an API
  key is available. Its claims should start below the review threshold.
