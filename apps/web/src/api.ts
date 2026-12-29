// Everything the interface knows about the server. The access token stays in this browser tab.

export type Status =
  | "CONFIRMED" | "REVIEW_REQUIRED" | "INSUFFICIENT_EVIDENCE" | "NOT_APPLICABLE" | "PROCESSING_ERROR";
export type RunState = "RECEIVED" | "READY" | "REVIEW_REQUIRED" | "PROCESSING_ERROR";
export type ReviewState = "PENDING" | "NEEDS_INFO" | "APPROVED" | "REJECTED";

export interface Me { id: string; name: string; tenant: string; role: string; permissions: string[] }
export interface DocumentSummary {
  id: string; filename: string; size_bytes: number; type: string | null; title: string | null;
  version_label: string | null; status: string | null; issued_at: string | null; effective_at: string | null;
  created_at: string; state: RunState; published: boolean;
}
export interface Finding { code: string; message: string; severity: "INFO" | "REVIEW"; page: number | null }
export interface Run {
  id: string; state: RunState; published: boolean; created_at: string; finished_at: string | null;
  error_code: string | null; error_message: string | null; parser_version: string; extractor_version: string;
}
export interface RunDetail extends Run {
  stages: { stage: string; at: string }[]; findings: Finding[];
  part_references: { part: string; revision: string | null; status: string; claims: number }[];
  comparison: null | {
    with_run: string; with_published: boolean; added: string[]; removed: string[];
    changed: { claim: string; before: unknown; after: unknown }[];
  };
  page_count: number; claim_count: number;
}
export interface DocumentDetail extends DocumentSummary { latest_run: RunDetail; runs: Run[] }
export interface Evidence {
  id: string; page: number; sheet_name: string | null; locator: { row?: number; corrected?: boolean }; quote: string;
  subject_key: string; predicate: string; object: Record<string, unknown>; confidence: number;
  extraction_method: string;
}
export interface EvidenceContext {
  id: string; quote: string; document_id: string; title: string; version_label: string | null;
  status: string | null; issued_at: string | null; page: number; sheet_name: string | null;
  row: number | null; rows: [number, string[]][] | null; has_image: boolean;
}
/** A piece of text on a scanned page. `at` is its place on the picture; `was` is what was read before a correction. */
export interface Piece { at: [number, number, number, number]; text: string; was?: string }
export interface PageDetail { number: number; width: number | null; height: number | null; pieces: Piece[] | null; has_image: boolean }
export interface ToUpdate {
  document_id: string; document: string;
  items: {
    part_number: string; says: string; expected: string[]; machines: string[]; machine_count: number;
    evidence: { id: string; page: number; row?: number; procedure?: string; step?: number }[];
  }[];
}
export interface ReleaseResult {
  document_id: string; change_ref: string | null; status: string | null; effective_date: string | null; checked_for: string | null;
  ready: boolean; problems: string[]; to_update: ToUpdate[]; settled: { part_number: string; about: string }[];
  machines: string[]; changes: Impact["changes"];
}
export interface HistoryEntry { actor_id: string; action: string; detail: Record<string, unknown>; created_at: string }
export interface PublishResult { published: boolean; conflicts_added: string[]; conflicts_resolved: string[] }
export interface Statement { says: string; document: string; authority: string; evidence_ids: string[] }
export interface Conflict { id: string; part_number: string; about: string; statements: Statement[] }
export interface CitedEvidence {
  id: string; document: string; page: number; row?: number; quote: string; standing?: string;
}
export interface Answer {
  status: Status; summary: string; findings: { text: string; evidence_ids: string[] }[]; conflicts: Conflict[];
  evidence: CitedEvidence[]; assumptions: string[]; warnings: string[]; missing_information: string[];
  recommended_next_action: string; rule_trace_ids: string[]; answered_by: string;
}
export interface TraceEvent {
  id: string; position: number; tool: string; input: Record<string, unknown>;
  output: { ok?: boolean; result?: { status: string | null }; error?: { code: string; message: string }; trace?: { rule_set_version?: string } };
  is_error: boolean; duration_ms: number;
}
/** What the user selected with a question. `document_ids` limits where facts are looked up. */
export type Context = Partial<Record<"machine_serial" | "part_number" | "revision" | "change_ref" | "product_family" | "as_of_date", string>> & { document_ids?: string[] };
export interface InvestigationSummary {
  id: string; question: string; state: "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED"; status: Status | null;
  created_at: string; finished_at: string | null;
}
export interface Investigation extends InvestigationSummary {
  context: Context; documents: Record<string, string>; // the chosen documents, with their names
  as_of: string; answer: Answer | null; error_message: string | null;
  provider: string | null; model_id: string | null; prompt_version: string | null; usage: Record<string, number> | null; trace: TraceEvent[];
  review_case_id: string | null;
}
export interface Review {
  id: string; investigation_id: string; state: ReviewState; priority: string; summary: string;
  created_by: string; created_at: string; assignee_id: string | null;
  decided_by: string | null; decided_at: string | null; reason: string | null;
  people: Record<string, string>; // names for the ids above
}
export interface ReviewEvent { action: string; actor: string; detail: Record<string, unknown>; created_at: string }
export interface Affected {
  part_number: string; conflicts: Conflict[];
  procedures: {
    procedure: string; title: string | null; calls?: string[];
    steps: { step: number; use: string; revision: string | null; evidence_id: string }[];
  }[];
  listed_in: {
    document: string; revision: string | null; quantity: number | null; serial_from: string | null;
    serial_to: string | null; evidence_id: string;
  }[];
}
export interface Impact {
  change_ref: string; status: string; effective_date: string | null; as_of_date: string; machines: string[];
  changes: (Affected & {
    from_revision: string; to_revision: string; serial_from: string | null; serial_to: string | null;
    excluded: [string, string][];
  })[];
}
export interface Side {
  says: string; document_id: string; document: string; differs: boolean;
  places: { evidence_id: string; page: number; row: number | null; procedure: string | null; step: number | null; quote: string }[];
}
export interface Discrepancy {
  id: string; product_family: string; part_number: string; attribute: string; sides: Side[]; machines: string[];
  machine_count: number; first_seen_at: string; changed_at: string; resolved_at: string | null;
  owner_id: string | null; owner: string | null; due_on: string | null; note: string | null;
}
export interface Draft { draft_id: string; kind: string; draft: Record<string, unknown> }
export interface SlackBlock { type: string; text?: { text: string }; elements?: { text: string }[] }
export interface Delivery { state: "SENDING" | "SENT" | "FAILED" | "UNKNOWN"; error: string | null; started_at: string }

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string, readonly problems: string[] = []) {
    super(message);
  }
}

const KEY = "revwise-token";
export const token = {
  get: () => sessionStorage.getItem(KEY),
  set: (value: string) => sessionStorage.setItem(KEY, value),
  clear: () => sessionStorage.removeItem(KEY),
};
let onSignedOut = () => {};
export const whenSignedOut = (handler: () => void) => { onSignedOut = handler; };

async function send(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      ...init, headers: { ...init.headers, Authorization: `Bearer ${token.get() ?? ""}` },
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "UNREACHABLE", "The server cannot be reached. Check that the API is running.");
  }
  if (response.ok) return response;
  if (response.status === 401) { token.clear(); onSignedOut(); }
  const body = await response.json().catch(() => null);
  if (body?.error) throw new ApiError(response.status, body.error.code, body.error.message, body.error.problems);
  const first = body?.detail?.[0];
  const where = first ? `${first.loc?.slice(1).join(" ")}: ${first.msg}` : `Error ${response.status}.`;
  throw new ApiError(response.status, "INVALID", where);
}

export const get = async <T>(path: string, signal?: AbortSignal): Promise<T> =>
  (await send(path, { signal })).json();
export const post = async <T>(path: string, body?: unknown): Promise<T> =>
  (await send(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}),
  })).json();
export const upload = async (form: FormData): Promise<{ id: string; already_uploaded: boolean }> =>
  (await send("/documents", { method: "POST", body: form })).json();
export const picture = async (path: string, signal?: AbortSignal): Promise<string> =>
  URL.createObjectURL(await (await send(path, { signal })).blob());

/** Follow an investigation. The browser's own EventSource cannot send the access token. */
export async function follow(id: string, signal: AbortSignal, onEvent: (name: string) => void): Promise<void> {
  const reader = (await send(`/investigations/${id}/events`, { signal })).body!.getReader();
  const decoder = new TextDecoder();
  let waiting = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    waiting += decoder.decode(value, { stream: true });
    const events = waiting.split("\n\n");
    waiting = events.pop() ?? "";
    for (const event of events) onEvent(/^event: (\w+)/m.exec(event)?.[1] ?? "message");
  }
}

export type Share = [number, number];
export interface BenchmarkRun {
  id: string; state: string; provider: string; model: string;
  versions: { purpose?: string; prompt?: string; checks?: string; gold_set_reviewed?: boolean } & Record<string, unknown>;
  created_at: string; finished_at: string | null; error_message: string | null;
  metrics: null | {
    passed: Share; facts: Share; evidence: Share; tool_success: Share; unsafe: number; failed: number;
    corrected: number; replaced_by_rules: number; seconds_p50: number; seconds_p95: number;
    estimated_api_cost: number | null; families: Record<string, Share>; model_settings?: Record<string, unknown>;
  };
}
export interface BenchmarkCase {
  case_id: string; family: string; question: string; rationale: string; passed: boolean; expected_status: string;
  status: string; answer: Answer | null; tool_calls: unknown[]; latency_ms: number;
  grades: { facts: boolean | null; evidence: boolean | null; unsafe: boolean; error: string | null; rejections?: string[] };
}
export interface BenchmarkDetail extends BenchmarkRun { cases: BenchmarkCase[] }
