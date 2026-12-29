import { type FormEvent, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMay } from "../App";
import { type DocumentDetail, type Evidence, type HistoryEntry, type PublishResult, post } from "../api";
import { Badge, Button, Card, Empty, Field, Loaded, PageTitle, Problem, day, field, useAction, useLoad, when, words } from "../ui";
import { Details } from "./Documents";
import { useEvidence } from "./EvidenceViewer";
import { ChangeImpact } from "./Impact";
import { CorrectText } from "./CorrectText";
import { ReleaseCheck, isPlanned } from "./ReleaseCheck";

export function DocumentPage() {
  const { id = "" } = useParams();
  const loaded = useLoad<DocumentDetail>(`/documents/${id}`, (d) => d.state === "RECEIVED" && 1000);
  const may = useMay();
  // Kept here, by content, so that values already compared stay ticked when a correction changes others.
  const [compared, setCompared] = useState<ReadonlySet<string>>(new Set());
  return (
    <Loaded of={loaded}>
      {(d) => (
        <div className="space-y-6">
          <PageTitle aside={
            <div className="flex items-center gap-3">
              {d.published && may("investigations:create") && (
                <Link to="/" state={{ question: "", context: { document_ids: [d.id] } }} className="text-sm font-medium text-accent underline underline-offset-2">Ask about this document</Link>
              )}
              <Badge large code={d.state} />
            </div>}>{d.title ?? d.filename}{d.version_label && `, ${d.version_label}`}</PageTitle>
          <dl className="flex flex-wrap gap-x-10 gap-y-3 text-sm">
            {([["Type", d.type ? words(d.type) : "Unknown"], ["Status", d.status ? words(d.status) : "Unknown"],
              ["Issued", day(d.issued_at)], ["Effective", d.effective_at && day(d.effective_at)], ["File", d.filename],
              ["Read with", `${d.latest_run.parser_version}, ${d.latest_run.extractor_version}`],
              ["Used by the rules", d.runs.some((r) => r.published) ? "Yes" : "No"]] as const).filter(([, v]) => v).map(([k, v]) => (
              <div key={k}><dt className="text-muted">{k}</dt><dd className="font-medium">{v}</dd></div>
            ))}
          </dl>
          {d.latest_run.error_message && <Problem error={new Error(d.latest_run.error_message)} />}
          <Findings document={d} />
          {may("documents:reprocess") && d.state !== "RECEIVED" && d.latest_run.findings.some((f) => f.code === "READ_FROM_SCAN") && (
            <CorrectText key={`text-${d.latest_run.id}`} document={d} reload={loaded.reload} />
          )}
          <Manage key={d.latest_run.id} document={d} reload={loaded.reload} compared={compared} setCompared={setCompared} />
          {d.type === "ENGINEERING_CHANGE_NOTICE" && (isPlanned(d)
            ? (d.state === "READY" || d.state === "REVIEW_REQUIRED") && <ReleaseCheck key={`release-${d.latest_run.id}`} document={d} />
            : <ChangeImpact documentId={d.id} />)}
          {d.state !== "RECEIVED" && d.latest_run.claim_count > 0 && <Claims document={d} />}
        </div>
      )}
    </Loaded>
  );
}

function Findings({ document: { latest_run: run } }: { document: DocumentDetail }) {
  const changes = run.comparison && [...run.comparison.added.map((c) => `New: ${c}`), ...run.comparison.removed.map((c) => `Gone: ${c}`),
    ...run.comparison.changed.map((c) => `Changed: ${c.claim}, from ${JSON.stringify(c.before)} to ${JSON.stringify(c.after)}`)];
  if (run.findings.length === 0 && !changes?.length) return null;
  return (
    <Card title="Findings">
      <ul className="space-y-2 text-sm">
        {run.findings.map((f, i) => (
          <li key={i} className="flex gap-3">
            <span className={`w-20 shrink-0 font-semibold ${f.severity === "REVIEW" ? "text-warn" : "text-muted"}`}>{f.severity === "REVIEW" ? "Check" : "Note"}</span>
            <span>{f.message}{f.page && <span className="text-muted"> (page {f.page})</span>}</span>
          </li>
        ))}
        {changes?.map((c) => <li key={c} className="flex gap-3"><span className="w-20 shrink-0 font-semibold text-muted">Compared</span>{c}</li>)}
      </ul>
    </Card>
  );
}

/** The same value on the same page. If a new reading gives it again, it need not be compared again. */
const same = (e: Evidence) => JSON.stringify([e.page, e.subject_key, e.predicate, e.object, e.quote]);
const detailsOf = (d: DocumentDetail) => JSON.stringify([d.id, d.title, d.version_label, d.status, d.issued_at, d.effective_at]);

function Manage({ document: d, reload, compared, setCompared }: {
  document: DocumentDetail; reload: () => void; compared: ReadonlySet<string>; setCompared: (next: ReadonlySet<string>) => void;
}) {
  const may = useMay();
  const history = useLoad<HistoryEntry[]>(`/documents/${d.id}/history`);
  const { busy, error, run } = useAction();
  const [note, setNote] = useState("");
  const [effect, setEffect] = useState<PublishResult | null>(null);
  const scanned = d.latest_run.findings.some((f) => f.code === "READ_FROM_SCAN") && !d.latest_run.published;
  const values = useLoad<Evidence[]>(scanned ? `/documents/${d.id}/evidence` : null);
  const read = (values.data ?? []).filter((e) => e.extraction_method === "RECOGNISED");
  const confirmed = scanned ? [...(compared.has(detailsOf(d)) ? [DETAILS] : []), ...read.filter((e) => compared.has(same(e))).map((e) => e.id)] : [];
  const unconfirmed = !scanned ? 0 : !values.data ? 1 : read.length + 1 - confirmed.length;
  const form = useRef<HTMLFormElement>(null);
  const published = d.runs.some((r) => r.published);
  const open = d.latest_run.findings.some((f) => f.severity === "REVIEW" && f.code !== "READ_FROM_SCAN");
  const readable = d.state === "READY" || d.state === "REVIEW_REQUIRED";
  const change = (action: "publish" | "withdraw") => run(async () => {
    const body = action === "publish" ? { run_id: d.latest_run.id, note: note.trim() || null, confirmed } : { note };
    setEffect(await post<PublishResult>(`/documents/${d.id}/${action}`, body));
    setNote(""); reload(); history.reload();
  });
  const reprocess = (event: FormEvent) => {
    event.preventDefault();
    run(async () => {
      const given = Object.fromEntries([...new FormData(form.current!)].filter(([, v]) => v !== ""));
      await post(`/documents/${d.id}/reprocess`, given); reload();
    });
  };
  if (!may("documents:reprocess") && !history.data?.length) return null;
  return (
    <Card title="Manage">
      <div className="space-y-5">
        {effect && (
          <div role="status" className="rounded-lg bg-accent-soft px-4 py-3 text-sm">
            <p className="font-semibold">{effect.published ? "Published. The rules and search now use this document." : "Withdrawn. The rules and search no longer use this document."}</p>
            {effect.conflicts_added.length > 0 && <p>New disagreements: {effect.conflicts_added.map(words).join(", ")}</p>}
            {effect.conflicts_resolved.length > 0 && <p>Resolved: {effect.conflicts_resolved.map(words).join(", ")}</p>}
          </div>
        )}
        {may("documents:publish") && readable && (!d.latest_run.published || published) && (
          <div className="space-y-3">
            {scanned && (
              <Loaded of={values}>
                {() => <Confirm document={d} values={read} left={unconfirmed} compared={compared} change={setCompared} />}
              </Loaded>
            )}
            {(!d.latest_run.published && open) || published ? (
              <Field name="Reason" hint={published ? "Needed to withdraw the document" : "This document has findings to check. Say why it can be published."}>
                <input className={field} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} />
              </Field>
            ) : null}
            <div className="flex flex-wrap gap-3">
              {!d.latest_run.published && <Button disabled={busy || unconfirmed > 0 || (open && note.trim().length < 5)} onClick={() => change("publish")}>Publish</Button>}
              {published && <Button quiet disabled={busy || note.trim().length < 5} onClick={() => change("withdraw")}>Withdraw</Button>}
            </div>
          </div>
        )}
        <Problem error={error} />
        {may("documents:reprocess") && d.state !== "RECEIVED" && (
          <details className="text-sm">
            <summary className="cursor-pointer font-medium">Read the file again</summary>
            <form ref={form} onSubmit={reprocess} className="mt-3 space-y-4"><Details /><Button type="submit" quiet disabled={busy}>Read again</Button></form>
          </details>
        )}
        {history.data && history.data.length > 0 && (
          <div className="text-sm">
            <h3 className="mb-1 font-semibold">History</h3>
            <ul className="space-y-1">
              {history.data.map((h) => (
                <li key={h.created_at}>{words(h.action.split(".")[1] ?? h.action)} <span className="text-muted">{when(h.created_at)}{h.detail.note ? `: ${String(h.detail.note)}` : ""}</span></li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Card>
  );
}

const DETAILS = "details";

/** Text recognition can confuse characters, so a person compares every value with the picture of the page. */
function Confirm({ document: d, values, left, compared, change }: {
  document: DocumentDetail; values: Evidence[]; left: number; compared: ReadonlySet<string>; change: (next: ReadonlySet<string>) => void;
}) {
  const open = useEvidence();
  const toggle = (what: string) => {
    const next = new Set(compared);
    if (!next.delete(what)) next.add(what);
    change(next);
  };
  const details = [d.title, d.version_label, d.status && words(d.status), d.issued_at && `issued ${day(d.issued_at)}`, d.effective_at && `effective ${day(d.effective_at)}`];
  const row = "flex items-baseline gap-x-3 py-2.5";
  return (
    <fieldset className="rounded-lg border border-line px-4 py-3 text-sm">
      <legend className="px-1 font-semibold">Compare with the scan: {left} left</legend>
      <p className="mb-1 text-muted">Open each source and tick the value only if it matches. If one is wrong, correct the text above.</p>
      <ul className="divide-y divide-line">
        <li className={row}>
          <input id="confirm-details" type="checkbox" checked={compared.has(detailsOf(d))} onChange={() => toggle(detailsOf(d))} />
          <label htmlFor="confirm-details" className="min-w-0 flex-1">{details.filter(Boolean).join(", ") || "Name, version, status and dates"}</label>
        </li>
        {values.map((e) => (
          <li key={e.id} className={row}>
            <input id={`confirm-${e.id}`} type="checkbox" checked={compared.has(same(e))} onChange={() => toggle(same(e))} />
            <label htmlFor={`confirm-${e.id}`} className="min-w-0 flex-1">
              <span className="font-medium">{e.subject_key}</span> {words(e.predicate).toLowerCase()}: {plain(e.object)}
              {e.confidence < 0.5 && <span className="font-semibold text-warn"> The two readings differ here.</span>}
              {e.locator.corrected && <span className="font-semibold text-warn"> Corrected by hand.</span>}
            </label>
            <button type="button" onClick={() => open(e.id)} className="font-medium text-accent underline underline-offset-2">Page {e.page}</button>
          </li>
        ))}
      </ul>
    </fieldset>
  );
}

const plain = (values: Record<string, unknown>) => Object.entries(values).map(([k, v]) => `${words(k).toLowerCase()} ${String(v)}`).join(", ");

function Claims({ document: d }: { document: DocumentDetail }) {
  const evidence = useLoad<Evidence[]>(`/documents/${d.id}/evidence`);
  const open = useEvidence();
  const [wanted, setWanted] = useState("");
  return (
    <Card title={`What was read (${d.latest_run.claim_count})`} aside={
      <input aria-label="Filter" placeholder="Filter" className={`${field} max-w-48`} value={wanted} onChange={(e) => setWanted(e.target.value)} />}>
      <Loaded of={evidence}>
        {(all) => {
          const items = all.filter((e) => `${e.subject_key} ${e.predicate} ${e.quote}`.toLowerCase().includes(wanted.toLowerCase()));
          return items.length === 0 ? <Empty>Nothing matches.</Empty> : (
            <ul className="-my-3 divide-y divide-line text-sm">
              {items.map((e) => (
                <li key={e.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-3">
                  <span className="w-28 shrink-0 font-semibold">{e.subject_key}</span>
                  <span className="min-w-0 flex-1 basis-64">{e.quote}<span className="block text-xs text-muted">{words(e.predicate)}{e.extraction_method === "RECOGNISED" ? `, from a scan${e.locator.corrected ? ", corrected by hand" : ""}` : e.confidence < 0.8 && ", uncertain"}</span></span>
                  <button type="button" onClick={() => open(e.id)} className="font-medium text-accent underline underline-offset-2">{e.locator.row ? `Row ${e.locator.row}` : `Page ${e.page}`}</button>
                </li>
              ))}
            </ul>
          );
        }}
      </Loaded>
    </Card>
  );
}
