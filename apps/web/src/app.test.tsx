import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { App } from "./App";
import { type BenchmarkRun, type DocumentDetail, type ReleaseResult, follow, token } from "./api";
import { comparable, differences } from "./pages/Evaluation";
import { type ReportBody, asMarkdown } from "./pages/Impact";
import { asList, isPlanned } from "./pages/ReleaseCheck";
import { Text } from "./ui";

const ADMIN = { id: "usr_1", name: "A", tenant: "Test", role: "ADMIN", permissions: ["documents:write", "documents:reprocess", "documents:publish",
  "investigations:create", "reviews:create", "reviews:decide", "reports:create", "comms:draft", "comms:send", "evaluations:run", "discrepancies:plan"] };
const VIEWER = { ...ADMIN, role: "VIEWER", permissions: [] };
const conflict = { id: "cf_1", part_number: "SEAL-204", about: "REVISION", statements: [
  { says: "do not fit B", document: "ECN-0241, Issue 1", authority: "APPROVED_ECN", evidence_ids: ["ev_1"] },
  { says: "fit B", document: "Manual, Revision 2", authority: "RELEASED_MANUAL", evidence_ids: ["ev_2"] }] };
const investigation = { id: "inv_1", question: "Can SEAL-204 Revision B be used on PX40-1642?", state: "COMPLETED", status: "REVIEW_REQUIRED",
  created_at: "2026-12-29T10:00:00Z", finished_at: "2026-12-29T10:01:00Z", context: {}, documents: {}, as_of: "2026-12-29", error_message: null, provider: "rules",
  model_id: "rules-only", usage: {}, trace: [], review_case_id: null, answer: { status: "REVIEW_REQUIRED", summary: "The documents disagree.",
    findings: [{ text: "The manual still says B.", evidence_ids: ["ev_2"] }], conflicts: [conflict],
    evidence: [{ id: "ev_1", document: "ECN-0241, Issue 1", page: 2, quote: "x" }, { id: "ev_2", document: "Manual, Revision 2", page: 4, quote: "y" }],
    assumptions: [], warnings: ["A warning."], missing_information: [], recommended_next_action: "Open an engineering review.", rule_trace_ids: [], answered_by: "rules" } };

let sent: { path: string; body: unknown }[];
/** Answers requests from a table. A function decides anew for every request. */
function server(routes: Record<string, unknown>) {
  sent = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = url.replace("/api/v1", "");
    if (init.method === "POST") sent.push({ path, body: JSON.parse(String(init.body)) });
    const key = Object.keys(routes).filter((r) => path === r || path.startsWith(`${r}?`)).sort((a, b) => b.length - a.length)[0];
    const found = key === undefined ? undefined : routes[key];
    const value = typeof found === "function" ? found() : found;
    if (value instanceof Response) return value;
    return value === undefined ? new Response(JSON.stringify({ error: { code: "NOT_FOUND", message: `No ${path}` } }), { status: 404 }) : new Response(JSON.stringify(value));
  }));
}
const show = (path: string) => render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);
beforeEach(() => token.set("t"));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); sessionStorage.clear(); });

test("a refused token is explained and not kept", async () => {
  token.clear();
  server({ "/me": () => new Response(JSON.stringify({ error: { code: "NOT_SIGNED_IN", message: "A valid access token is required." } }), { status: 401 }) });
  show("/");
  await userEvent.type(screen.getByLabelText(/Access token/), "wrong{Enter}");
  expect((await screen.findByRole("alert")).textContent).toContain("valid access token");
  expect(token.get()).toBeNull();
});

test("every visitor can get the source code, as the licence asks", async () => {
  server({ "/me": VIEWER, "/investigations/inv_1": investigation });
  show("/investigations/inv_1");
  expect((await screen.findByRole("link", { name: /Source code/ })).getAttribute("href")).toMatch(/^https:/);
});

test("an answer shows both sides, its warnings and where each statement stands", async () => {
  server({ "/me": ADMIN, "/investigations/inv_1": investigation });
  show("/investigations/inv_1");
  const table = await screen.findByRole("table");
  expect(within(table).getByText("Do not fit B")).toBeTruthy();
  expect(within(table).getByText("Fit B")).toBeTruthy();
  expect(within(table).getByRole("button", { name: "Page 4" })).toBeTruthy();
  expect(screen.getByText("A warning.")).toBeTruthy();
  expect(screen.getByText(/without a language model/)).toBeTruthy();
});

test("what a role may not do is not offered", async () => {
  server({ "/me": VIEWER, "/investigations/inv_1": investigation });
  show("/investigations/inv_1");
  await screen.findByRole("table");
  expect(screen.queryByRole("button", { name: "Open a review case" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Draft an impact report" })).toBeNull();
});

test("a failed investigation gives no answer", async () => {
  server({ "/me": ADMIN, "/investigations/inv_1": { ...investigation, state: "FAILED", status: "PROCESSING_ERROR", answer: null, error_message: "The language model is busy." } });
  show("/investigations/inv_1");
  expect((await screen.findByRole("alert")).textContent).toBe("The language model is busy. No answer was given.");
});

test("a failed or unclear question can be asked again without typing it again", async () => {
  const failed = { ...investigation, state: "FAILED", status: "PROCESSING_ERROR", answer: null, error_message: "Busy.", context: { part_number: "SEAL-204" } };
  server({ "/me": ADMIN, "/investigations/inv_1": failed, "/investigations": { id: "inv_1", state: "QUEUED", items: [], total: 0 }, "/reviews": [], "/documents": { items: [], total: 0 } });
  show("/investigations/inv_1");
  await userEvent.click(await screen.findByRole("button", { name: "Ask again" }));
  expect((await screen.findByLabelText<HTMLTextAreaElement>("What do you need to know?")).value).toBe(investigation.question);
  await userEvent.type(screen.getByLabelText(/Machine serial/), "PX40-1500");
  await userEvent.click(screen.getByRole("button", { name: "Investigate" }));
  await waitFor(() => expect(sent).toEqual([{ path: "/investigations", body: { question: investigation.question, context: { part_number: "SEAL-204", machine_serial: "PX40-1500" } } }]));
});

test("a question can be limited to chosen documents, and the answer says so", async () => {
  const file = (id: string, title: string, status = "RELEASED") => ({ ...document_, id, title, version_label: "1", status, published: true });
  const done = { ...investigation, context: { document_ids: ["dv_m"] }, documents: { dv_m: "Manual, 1" } };
  server({ "/me": ADMIN, "/documents": { items: [file("dv_m", "Manual"), file("dv_o", "Old catalog", "SUPERSEDED")], total: 2 }, "/reviews": [],
    "/investigations": { id: "inv_1", state: "QUEUED", items: [], total: 0 }, "/investigations/inv_1": done });
  show("/");
  await userEvent.type(await screen.findByLabelText("What do you need to know?"), "What does it say?");
  await userEvent.click(screen.getByText("Look only in certain documents"));
  expect(await screen.findByText("(superseded)")).toBeTruthy();
  await userEvent.click(screen.getByRole("checkbox", { name: "Manual, 1" }));
  await userEvent.click(screen.getByRole("button", { name: "Investigate" }));
  await waitFor(() => expect(sent).toEqual([{ path: "/investigations", body: { question: "What does it say?", context: { document_ids: ["dv_m"] } } }]));
  expect((await screen.findByText(/Searched only in/)).textContent).toContain("Manual, 1");
  await userEvent.click(screen.getByRole("button", { name: "Ask again" })); // the choice is kept
  expect((await screen.findByRole<HTMLInputElement>("checkbox", { name: "Manual, 1" })).checked).toBe(true);
});

test("disagreements say where to look first, and someone can take care of them", async () => {
  const at = (id: string, page: number, step: number | null = null) => ({ evidence_id: id, page, row: null, procedure: step ? "SP-04" : null, step, quote: "x" });
  const entry = (id: string, part: string, due: string | null) => ({ id, product_family: "PX-40", part_number: part, attribute: "REVISION", machines: ["PX40-1642"], machine_count: 3,
    first_seen_at: "2026-12-29T10:00:00Z", changed_at: "2026-12-29T10:00:00Z", resolved_at: null, owner_id: null, owner: null, due_on: due, note: null, sides: [
      { says: "fit C", document_id: "dv_e", document: "ECN-0241, Issue 1", differs: false, places: [at("ev_1", 2)] },
      { says: "fit B", document_id: "dv_m", document: "Manual, Revision 2", differs: true, places: [at("ev_2", 4, 3)] }] });
  server({ "/me": ADMIN, "/discrepancies": [entry("dc_1", "AAA-100", null), entry("dc_2", "SEAL-204", "2020-01-01")], "/discrepancies/dc_2": {}, "/discrepancies/check": { opened: 1, closed: 0, open: 2 } });
  show("/disagreements");
  const shown = await screen.findAllByRole("article");
  expect(shown[0]!.textContent).toContain("SEAL-204"); // overdue, so it comes first
  const late = within(shown[0]!);
  expect(late.getByText("Overdue")).toBeTruthy();
  expect(within(late.getByRole("table", { name: "Look here first" })).getByRole("button", { name: "SP-04, step 3, page 4" })).toBeTruthy();
  expect(within(late.getByRole("table", { name: "Compared with" })).getByText("ECN-0241, Issue 1")).toBeTruthy();
  expect(shown[0]!.textContent).toContain("PX40-1642 and 2 more");
  await userEvent.type(late.getByLabelText("Plan"), "Correct step 3");
  await userEvent.click(late.getByRole("button", { name: "Save the plan" }));
  await waitFor(() => expect(sent).toEqual([{ path: "/discrepancies/dc_2", body: { due_on: "2020-01-01", note: "Correct step 3" } }]));
  await userEvent.click(screen.getByRole("button", { name: "Check now" }));
  expect((await screen.findByText(/1 new, 0 settled/))).toBeTruthy();
});

test("a decision needs a reason and sends exactly what was chosen", async () => {
  const review = { id: "rc_1", investigation_id: "inv_1", state: "PENDING", priority: "HIGH", summary: "Decide.", created_at: "2026-12-29T10:00:00Z", decided_at: null, reason: null,
    created_by: "usr_2", assignee_id: null, decided_by: null, people: { usr_2: "Asha" } };
  server({ "/me": ADMIN, "/reviews": [review], "/investigations/inv_1": investigation, "/reviews/rc_1/decisions": review, "/reviews/rc_1/assignment": review });
  show("/reviews");
  const approve = await screen.findByRole<HTMLButtonElement>("button", { name: "Approve" });
  expect(screen.getByText("Not assigned.").parentElement!.textContent).toContain("by Asha");
  await userEvent.click(screen.getByRole("button", { name: "Take this case" }));
  expect(sent.splice(0)).toEqual([{ path: "/reviews/rc_1/assignment", body: { assigned: true } }]);
  expect(approve.disabled).toBe(true);
  await userEvent.type(screen.getByLabelText(/Decision and reason/), "Fit Revision C.");
  await userEvent.click(screen.getByRole("button", { name: "Reject" }));
  await waitFor(() => expect(sent).toEqual([{ path: "/reviews/rc_1/decisions", body: { decision: "REJECTED", reason: "Fit Revision C." } }]));
});

const read = { id: "run_1", state: "REVIEW_REQUIRED", published: false, created_at: "", finished_at: "", error_code: null, error_message: null, parser_version: "", extractor_version: "",
  stages: [], findings: [{ code: "X", message: "A row was not read.", severity: "REVIEW", page: 1 }], part_references: [], comparison: null, page_count: 1, claim_count: 0 };
const document_ = { id: "dv_1", filename: "a.csv", size_bytes: 1, type: "BOM_EXPORT", title: "BOM", version_label: "1", status: "RELEASED", issued_at: "2026-12-01", effective_at: null,
  created_at: "", state: "REVIEW_REQUIRED", published: false, latest_run: read, runs: [read] };

const approved = { id: "rc_1", investigation_id: "inv_1", state: "APPROVED", priority: "HIGH", summary: "Decide the seal.", created_by: "usr_1", created_at: "2026-12-29T10:00:00Z",
  assignee_id: null, decided_by: "usr_1", decided_at: "2026-12-29T11:00:00Z", reason: "Fit Revision C.", people: { usr_1: "A" } };
const message = { draft_id: "dr_1", kind: "SLACK_MESSAGE", draft: { message: { blocks: [{ type: "header", text: { text: "Engineering decision: SEAL-204" } },
  { type: "section", text: { text: "*Decision of 29 Dec 2026*\nFit C &amp; keep &lt;B&gt;" } }] } } };

test("a Slack message is shown first and sent only after a second click", async () => {
  let delivery: unknown = null;
  const routes = { "/me": ADMIN, "/reviews": [approved], "/investigations/inv_1": investigation, "/reviews/rc_1/slack-message": message,
    "/deliveries/slack": { configured: true }, "/drafts/dr_1/delivery": () => delivery };
  server(routes);
  show("/reviews#rc_1");
  await userEvent.click(await screen.findByRole("button", { name: "Draft a Slack message" }));
  const box = within(await screen.findByRole("region", { name: "Slack message" }));
  expect(box.getByText("Fit C & keep <B>")).toBeTruthy();
  await userEvent.click(await box.findByRole("button", { name: "Send to Slack" }));
  expect(sent.map((s) => s.path)).toEqual(["/reviews/rc_1/slack-message"]); // only asked so far
  delivery = { state: "UNKNOWN", error: "Slack did not answer in time.", started_at: "2026-12-29T11:05:00Z" };
  await userEvent.click(box.getByRole("button", { name: "Yes, send it" }));
  expect(await box.findByText(/not known whether this arrived/)).toBeTruthy();
  delivery = { state: "SENT", error: null, started_at: "2026-12-29T11:06:00Z" };
  await userEvent.click(box.getByRole("button", { name: "Send again" }));
  await userEvent.click(box.getByRole("button", { name: "Yes, send it" }));
  expect(await box.findByText(/Sent to Slack/)).toBeTruthy();
  expect(box.queryByRole("button")).toBeNull();
  expect(sent.slice(1).map((s) => s.body)).toEqual([{ again: false }, { again: true }]);
});

test("without Slack the message can only be copied", async () => {
  server({ "/me": ADMIN, "/reviews": [approved], "/investigations/inv_1": investigation, "/reviews/rc_1/slack-message": message,
    "/deliveries/slack": { configured: false }, "/drafts/dr_1/delivery": () => new Response("null") });
  show("/reviews#rc_1");
  await userEvent.click(await screen.findByRole("button", { name: "Draft a Slack message" }));
  expect(await screen.findByText(/Slack is not set up/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Send to Slack" })).toBeNull();
});

test("a document with findings needs a reason, and a refusal lists the problems", async () => {
  server({ "/me": ADMIN, "/documents/dv_1": document_, "/documents/dv_1/history": [], "/documents/dv_1/publish": () =>
    new Response(JSON.stringify({ error: { code: "DOES_NOT_FIT", message: "They would not fit together.", problems: ["SEAL-204 revision D is unknown."] } }), { status: 409 }) });
  show("/documents/dv_1");
  const publish = await screen.findByRole<HTMLButtonElement>("button", { name: "Publish" });
  expect(publish.disabled).toBe(true);
  await userEvent.type(screen.getByLabelText(/Reason/), "It is fine");
  await userEvent.click(publish);
  expect((await screen.findByRole("alert")).textContent).toContain("SEAL-204 revision D is unknown.");
  expect(sent[0]!.body).toEqual({ run_id: "run_1", note: "It is fine", confirmed: [] });
});

test("a scan can only be published after every value was compared", async () => {
  const scan = { ...read, findings: [{ code: "READ_FROM_SCAN", message: "Read by text recognition.", severity: "REVIEW", page: 1 }], claim_count: 1 };
  const value = { id: "ev_9", page: 2, sheet_name: null, locator: {}, quote: "Fit SEAL-204 Revision C", subject_key: "SP-04", predicate: "USES_PART",
    object: { part: "SEAL-204", revision: "C" }, confidence: 0.3, extraction_method: "RECOGNISED" };
  server({ "/me": ADMIN, "/documents/dv_1": { ...document_, latest_run: scan, runs: [scan] }, "/documents/dv_1/history": [], "/documents/dv_1/evidence": [value],
    "/documents/dv_1/publish": { published: true, conflicts_added: [], conflicts_resolved: [] } });
  show("/documents/dv_1");
  const publish = await screen.findByRole<HTMLButtonElement>("button", { name: "Publish" });
  const boxes = await screen.findAllByRole("checkbox");
  expect(boxes.length).toBe(2);
  expect(screen.getByText("The two readings differ here.")).toBeTruthy();
  await userEvent.click(boxes[0]!);
  expect(publish.disabled).toBe(true);
  await userEvent.click(boxes[1]!);
  await userEvent.click(publish);
  await waitFor(() => expect(sent.at(-1)?.body).toEqual({ run_id: "run_1", note: null, confirmed: ["details", "ev_9"] }));
});

test("a misread line is corrected next to the picture, and values already compared stay ticked", async () => {
  const finding = [{ code: "READ_FROM_SCAN", message: "Read by text recognition.", severity: "REVIEW", page: 1 }];
  const value = (id: string, quote: string) => ({ id, page: 1, sheet_name: null, locator: {}, quote, subject_key: quote, predicate: "HAS_STEP", object: { text: quote }, confidence: 0.6, extraction_method: "RECOGNISED" });
  const reading = (id: string) => ({ ...read, id, findings: finding, claim_count: 2 });
  let saved = false;
  server({ "/me": ADMIN, "/documents/dv_1/history": [],
    "/documents/dv_1": () => ({ ...document_, latest_run: reading(saved ? "run_2" : "run_1"), runs: [reading("run_1")] }),
    "/documents/dv_1/evidence": () => (saved ? [value("ev_3", "Good"), value("ev_4", "ORG-052")] : [value("ev_1", "Good"), value("ev_2", "ORG-082")]),
    "/documents/dv_1/pages/1": { number: 1, width: 600, height: 800, has_image: true, pieces: [{ at: [60, 80, 200, 90], text: "ORG-082" }, { at: [60, 100, 200, 110], text: "Good" }] },
    "/documents/dv_1/corrections": () => { saved = true; return { run_id: "run_2", state: "RECEIVED", already_waiting: false }; } });
  show("/documents/dv_1");
  await userEvent.click(await screen.findByRole("checkbox", { name: /Good has step/ }));
  await userEvent.click(screen.getByRole("button", { name: "Correct the text" }));
  const line = await screen.findByRole<HTMLInputElement>("textbox", { name: "Line 1" });
  const save = screen.getByRole<HTMLButtonElement>("button", { name: /^Save/ });
  await userEvent.type(screen.getByLabelText(/^Why/), "Compared with paper");
  expect(save.disabled).toBe(true); // nothing was changed yet
  await userEvent.clear(line);
  await userEvent.type(line, "ORG-052");
  await userEvent.click(screen.getByRole("button", { name: "Add a line below line 2" }));
  await userEvent.type(screen.getByRole("textbox", { name: "New line below line 2" }), "Step 2.");
  await userEvent.click(save);
  await waitFor(() => expect(sent).toEqual([{ path: "/documents/dv_1/corrections", body: { run_id: "run_1", note: "Compared with paper", changes: [
    { page: 1, piece: 0, text: "ORG-052", below: false }, { page: 1, piece: 1, text: "Step 2.", below: true }] } }]));
  expect((await screen.findByRole<HTMLInputElement>("checkbox", { name: /ORG-052 has step/ })).checked).toBe(false);
  expect(screen.getByRole<HTMLInputElement>("checkbox", { name: /Good has step/ }).checked).toBe(true);
});

test("events are read even if they arrive in pieces", async () => {
  const pieces = ["event: to", "ol\ndata: {}\n\nevent: tool\nda", "ta: {}\n", "\nevent: done\ndata: {}\n\n"];
  server({ "/investigations/inv_1/events": () => new Response(new ReadableStream({
    start(c) { for (const p of pieces) c.enqueue(new TextEncoder().encode(p)); c.close(); } })) });
  const seen: string[] = [];
  await follow("inv_1", new AbortController().signal, (name) => seen.push(name));
  expect(seen).toEqual(["tool", "tool", "done"]);
});

test("the latest run of every model is shown, with a warning where the setups differ", () => {
  const run = (id: string, model: string, prompt: string, passed: number, purpose = "development") =>
    ({ id, model, state: "COMPLETED", versions: { purpose, prompt }, metrics: { passed: [passed, 50] } }) as unknown as BenchmarkRun;
  const runs = [run("1", "a", "p3", 30), run("2", "b", "p3", 45), run("3", "a", "p3", 20), run("4", "c", "p2", 50), run("5", "b", "p3", 9, "holdout")];
  expect(comparable(runs, "development").map((r) => r.id)).toEqual(["4", "2", "1"]);
  expect(differences(comparable(runs, "development"))).toEqual(["prompt"]);
  expect(comparable(runs, "holdout").map((r) => r.id)).toEqual(["5"]);
  expect(differences(comparable(runs, "holdout"))).toEqual([]);
});

const used = { part_number: "SEAL-204", conflicts: [conflict], procedures: [{ procedure: "SP-04", title: "Replace the seal", steps: [{ step: 3, use: "INSTALLS", revision: "B", evidence_id: "ev_2" }] }],
  listed_in: [{ document: "Catalog, Revision 4", revision: "B", quantity: 1, serial_from: "PX40-1200", serial_to: null, evidence_id: "ev_3" }] };

test("a published change notice shows what it affects", async () => {
  const ecn = { ...document_, type: "ENGINEERING_CHANGE_NOTICE", published: true, runs: [{ ...read, published: true }] };
  server({ "/me": ADMIN, "/documents/dv_1": ecn, "/documents/dv_1/history": [], "/documents/dv_1/impact": { change_ref: "ECN-0241", status: "APPROVED", effective_date: "2026-11-01",
    as_of_date: "2026-12-29", machines: ["PX40-1642"], changes: [{ ...used, from_revision: "B", to_revision: "C", serial_from: "PX40-1600", serial_to: null, excluded: [] }] } });
  show("/documents/dv_1");
  const table = await screen.findByRole("table", { name: "Where SEAL-204 is used" });
  expect(within(table).getByText("SP-04, Replace the seal")).toBeTruthy();
  expect(within(table).getByText("Catalog, Revision 4")).toBeTruthy();
  expect(screen.getByText(/Registered machines covered: PX40-1642/)).toBeTruthy();
});

const planned = { document_id: "dv_1", change_ref: "ECN-0262", status: "DRAFT", effective_date: "2027-02-01", checked_for: "2027-02-01", ready: false, problems: [], settled: [],
  machines: ["PX40-1700"], changes: [], to_update: [{ document_id: "dv_b", document: "BOM, 2026-11", items: [{ part_number: "FLT-090", says: "fit A", expected: ["revision B"], machines: ["PX40-1700"],
    machine_count: 3, evidence: [{ id: "ev_5", page: 1, row: 9 }] }] }] };

test("a planned change shows what has to be updated first", async () => {
  const ecn = { ...document_, type: "ENGINEERING_CHANGE_NOTICE", status: "DRAFT", state: "READY" };
  server({ "/me": ADMIN, "/documents/dv_1": ecn, "/documents/dv_1/history": [], "/documents/dv_1/release-check": planned });
  show("/documents/dv_1");
  expect(await screen.findByText("1 document has to be updated first.")).toBeTruthy();
  const row = within(screen.getByRole("region", { name: "BOM, 2026-11" })).getAllByRole("row")[1]!;
  expect(row.textContent).toBe("FLT-090Fit ARevision BPX40-1700 and 2 moreRow 9");
  expect(asList(planned as unknown as ReleaseResult)).toContain('- [ ] FLT-090: says "fit A", should then: revision B. For: PX40-1700 and 2 more. Row 9');
});

test("a change that fits, one that cannot be released, and one in force are told apart", async () => {
  const ecn = { ...document_, type: "ENGINEERING_CHANGE_NOTICE", state: "READY" };
  server({ "/me": ADMIN, "/documents/dv_1": ecn, "/documents/dv_1/history": [], "/documents/dv_1/release-check": { ...planned, ready: true, to_update: [] } });
  show("/documents/dv_1");
  expect(await screen.findByText(/All other documents already fit/)).toBeTruthy();
  cleanup();
  server({ "/me": ADMIN, "/documents/dv_1": ecn, "/documents/dv_1/history": [], "/documents/dv_1/release-check": { ...planned, to_update: [], problems: ["SHFT-150 revision B is missing."] } });
  show("/documents/dv_1");
  expect(await screen.findByText("SHFT-150 revision B is missing.")).toBeTruthy();
  expect(isPlanned({ ...ecn, published: true, effective_at: "2020-01-01" } as unknown as DocumentDetail)).toBe(false);
  expect(isPlanned({ ...ecn, published: true, effective_at: "2999-01-01" } as unknown as DocumentDetail)).toBe(true);
});

test("the exported report is complete and its text cannot add formatting", () => {
  const report = { title: "Impact report", notice: "Draft", investigation_id: "inv_1", workspace: "Test", requested_by: "usr_1", requested_at: "2026-12-29", status: "REVIEW_REQUIRED", as_of_date: "2026-12-29", required_approver: "ADMIN",
    question: "Can <b>it</b> fit? # Title", context: { machine_serial: "PX40-1642" }, summary: { summary: "They disagree.", recommended_next_action: "Review it.", missing_information: [], assumptions: [] },
    findings: [{ text: "The manual says B.", evidence_ids: ["ev_2"] }], conflicts: [conflict], affected: [{ ...used, revisions: [{ revision: "C", status: "RELEASED" }] }], evidence: investigation.answer.evidence,
    trace: { model: "rules-only", prompt_version: "p3", rule_set_version: "ruleset-1", authority_policy_version: "authority-1", review_case_id: "rc_1", audit_events: [{ id: "ae_1", action: "investigation.created", at: "2026-12-29" }], tool_calls: [{ id: "te_1", tool: "check", error: false }],
      rule_results: [{ id: "te_1", asked: { part_number: "SEAL-204" }, status: "REVIEW_REQUIRED", summary: "disputed", change_notices: [{ change_ref: "ECN-0241", applicability: "APPLICABLE", checks: [{ name: "serial", met: true, detail: "in range" }] }] }] } };
  const text = asMarkdown(report as unknown as ReportBody);
  for (const part of ["Can \\<b\\>it\\</b\\> fit? \\# Title", "Manual, Revision 2, page 4", "SP-04: step 3 installs Revision B", "Catalog, Revision 4: Revision B", "ECN-0241 applicable: in range", "authority-1", "rc_1", "te_1", "ae_1", "Workspace Test"])
    expect(text).toContain(part);
});

test("names do not break across lines and text is never treated as markup", () => {
  const { container } = render(<Text>{"Fit SEAL-204 Revision B on PX40-1642 <img src=x>"}</Text>);
  expect(container.textContent).toBe("Fit SEAL-204 Revision B on PX40-1642 <img src=x>");
  expect([...container.querySelectorAll("span")].map((s) => s.textContent)).toEqual(["SEAL-204", "Revision B", "PX40-1642"]);
  expect(container.querySelector("img")).toBeNull();
});
