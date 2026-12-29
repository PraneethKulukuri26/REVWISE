import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMay } from "../App";
import { type Answer, type CitedEvidence, type Conflict, type Draft, type Investigation, type TraceEvent, follow, post } from "../api";
import { Badge, Button, Card, Loaded, PageTitle, Problem, Text, day, useAction, useLoad, words } from "../ui";
import { Sources } from "./EvidenceViewer";
import { Report, type ReportBody, asMarkdown } from "./Impact";

const TOOLS: Record<string, string> = {
  search_engineering_evidence: "Searched the documents",
  get_part_revision_history: "Looked up the revision history",
  check_serial_applicability: "Checked the rules",
  find_affected_procedures: "Looked for affected procedures",
  detect_document_conflicts: "Compared the documents",
  create_engineering_review: "Opened a review case",
};

export function InvestigationPage() {
  const { id = "" } = useParams();
  const loaded = useLoad<Investigation>(`/investigations/${id}`);
  const { data, reload } = loaded;
  const running = data !== null && !data.finished_at;
  useEffect(() => {
    if (!running) return;
    const stop = new AbortController();
    // If the stream breaks, look again after a moment instead of waiting forever.
    let timer: ReturnType<typeof setTimeout>;
    follow(id, stop.signal, reload).catch(() => { if (!stop.signal.aborted) timer = setTimeout(reload, 3000); });
    return () => { stop.abort(); clearTimeout(timer); };
  }, [id, running, reload]);
  return (
    <Loaded of={loaded}>
      {(i) => (
        <div className="space-y-6">
          <PageTitle aside={<Badge large code={i.status ?? i.state} />}><Text>{i.question}</Text></PageTitle>
          {Object.keys(i.documents).length > 0 && (
            <p className="text-sm text-muted">Searched only in: {Object.entries(i.documents).map(([id, label], n) => (
              <span key={id}>{n > 0 && "; "}<Link to={`/documents/${id}`} className="text-accent underline underline-offset-2">{label}</Link></span>
            ))}. The rules used all published documents.</p>
          )}
          {!i.finished_at && <p role="status" className="text-muted">Investigating. The steps appear below as they happen.</p>}
          {i.state === "FAILED" && (
            <Problem error={new Error(`${i.error_message ?? "The investigation failed."} No answer was given.`)} />
          )}
          {i.answer && <AnswerView answer={i.answer} />}
          {i.finished_at && <Actions investigation={i} reload={reload} />}
          <Trace events={i.trace} />
          {i.finished_at && (
            <p className="text-sm text-muted">
              Valid for {day(i.as_of)}. {i.model_id === "rules-only"
                ? "Answered by the rules alone, without a language model."
                : i.model_id && `Investigated by ${i.model_id}.`}
              {versions(i) && ` Setup: ${versions(i)}.`}
            </p>
          )}
        </div>
      )}
    </Loaded>
  );
}

/** The instructions and rules behind an answer, for whoever checks it later. */
const versions = (i: Investigation) => {
  const rules = i.trace.map((e) => e.output.trace?.rule_set_version).find(Boolean);
  return [i.model_id !== "rules-only" && i.prompt_version, rules].filter(Boolean).join(", ");
};

function AnswerView({ answer }: { answer: Answer }) {
  const names = Object.fromEntries(answer.evidence.map((e) => [e.id, e.document + (e.row ? `, row ${e.row}` : `, p. ${e.page}`)]));
  return (
    <>
      <section aria-label="Answer" className="space-y-4">
        <p className="max-w-3xl text-lg leading-relaxed"><Text>{answer.summary}</Text></p>
        {answer.warnings.map((w) => (
          <p key={w} className="rounded-lg bg-warn-soft px-4 py-3 text-sm text-warn">{w}</p>
        ))}
        {answer.missing_information.length > 0 && (
          <div className="text-sm">
            <h2 className="font-semibold">Still needed</h2>
            <ul className="mt-1 list-disc pl-5">{answer.missing_information.map((m) => <li key={m}>{m}</li>)}</ul>
          </div>
        )}
        {answer.recommended_next_action && (
          <p className="text-sm"><span className="font-semibold">Next: </span>{answer.recommended_next_action}</p>
        )}
      </section>
      {answer.conflicts.map((c) => <ConflictTable key={c.id} conflict={c} evidence={answer.evidence} />)}
      {answer.findings.length > 0 && (
        <Card title="What the documents show">
          <ul className="space-y-4">
            {answer.findings.map((f, n) => (
              <li key={n} className="space-y-1.5"><p><Text>{f.text}</Text></p><Sources ids={f.evidence_ids} names={names} /></li>
            ))}
          </ul>
        </Card>
      )}
      {answer.assumptions.map((a) => <p key={a} className="text-sm text-muted">{a}</p>)}
    </>
  );
}

export function ConflictTable({ conflict, evidence }: { conflict: Conflict; evidence: CitedEvidence[] }) {
  const places = Object.fromEntries(evidence.map((e) => [e.id, e.row ? `Row ${e.row}` : `Page ${e.page}`]));
  return (
    <Card title={`Disagreement about ${conflict.part_number}: ${words(conflict.about).toLowerCase()}`}>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead><tr className="border-b border-line text-muted">
            <th className="pb-2 pr-4 font-medium">Source</th><th className="pb-2 pr-4 font-medium">Says</th><th className="pb-2 font-medium">Where</th>
          </tr></thead>
          <tbody>
            {conflict.statements.map((s, i) => (
              <tr key={i} className="border-b border-line last:border-0">
                <td className="py-2.5 pr-4">{s.document}</td>
                <td className="py-2.5 pr-4 font-semibold">{s.says.charAt(0).toUpperCase() + s.says.slice(1)}</td>
                <td className="py-2.5"><Sources ids={s.evidence_ids} names={places} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Trace({ events }: { events: TraceEvent[] }) {
  if (events.length === 0) return null;
  return (
    <Card title="How this was investigated">
      <ol className="space-y-2 text-sm">
        {events.map((e) => (
          <li key={e.id}>
            <details>
              <summary className="cursor-pointer">
                <span className="font-medium">{TOOLS[e.tool] ?? words(e.tool)}</span>{" "}
                <span className="text-muted">
                  {["part_number", "revision", "change_ref", "procedure_ref", "machine_serial", "query"].map((k) => e.input[k]).filter(Boolean).join(" · ")}
                </span>{" "}
                {e.is_error ? <Badge code="FAILED" /> : e.output.result?.status && <Badge code={e.output.result.status} />}
              </summary>
              <pre className="mt-2 max-h-80 overflow-auto rounded-lg bg-bg p-3 text-xs">{JSON.stringify({ input: e.input, output: e.output }, null, 2)}</pre>
            </details>
          </li>
        ))}
      </ol>
    </Card>
  );
}

function Actions({ investigation: i, reload }: { investigation: Investigation; reload: () => void }) {
  const may = useMay();
  const { busy, error, run } = useAction();
  const [draft, setDraft] = useState<Draft | null>(null);
  const go = useNavigate();
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        {i.review_case_id
          ? <Link to={`/reviews#${i.review_case_id}`} className="rounded-lg bg-accent px-4 py-2 text-sm font-semibold text-on-accent">Go to the review case</Link>
          : may("reviews:create") && i.answer && i.answer.conflicts.length > 0 && (
            <Button disabled={busy} onClick={() => run(async () => { await post(`/investigations/${i.id}/review`); reload(); })}>Open a review case</Button>
          )}
        {may("reports:create") && i.answer && (
          <Button quiet disabled={busy} onClick={() => run(async () => setDraft(await post<Draft>(`/investigations/${i.id}/report`)))}>Draft an impact report</Button>
        )}
        {may("investigations:create") && (
          <Button quiet onClick={() => go("/", { state: { question: i.question, context: i.context } })}>
            {i.answer?.missing_information.length ? "Add what is missing" : "Ask again"}
          </Button>
        )}
      </div>
      <Problem error={error} />
      {draft && <DraftReport draft={draft} />}
    </div>
  );
}

function DraftReport({ draft }: { draft: Draft }) {
  const body = draft.draft as unknown as ReportBody;
  const save = (text: string, type: string, ending: string) => {
    const url = URL.createObjectURL(new Blob([text], { type }));
    Object.assign(document.createElement("a"), { href: url, download: `${draft.draft_id}.${ending}` }).click();
    URL.revokeObjectURL(url);
  };
  return (
    <Card title="Impact report (draft)" aside={
      <div className="flex gap-2">
        <Button quiet onClick={() => save(asMarkdown(body), "text/markdown", "md")}>Download</Button>
        <Button quiet onClick={() => save(JSON.stringify(body, null, 2), "application/json", "json")}>As data</Button>
      </div>}>
      <Report report={body} />
    </Card>
  );
}
