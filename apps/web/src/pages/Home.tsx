import { type FormEvent, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useMay } from "../App";
import { type Context, type DocumentSummary, type InvestigationSummary, type Review, post } from "../api";
import { Badge, Button, Card, Empty, Field, Loaded, Problem, field, useAction, useLoad, when, words } from "../ui";

const EXAMPLES = [
  "Can SEAL-204 Revision B be used on machine PX40-1642, and does the existing service procedure remain valid?",
  "Can SEAL-204 Revision B be used on machine PX40-1500?",
  "How many SCR-825 casing screws does a PX-40 pump have?",
];

export function Home() {
  const investigations = useLoad<{ items: InvestigationSummary[]; total: number }>("/investigations?limit=10", (d) =>
    d.items.some((i) => !i.finished_at) && 2000);
  const reviews = useLoad<Review[]>("/reviews?state=PENDING");
  const unclear = useLoad<{ items: DocumentSummary[]; total: number }>("/documents?state=REVIEW_REQUIRED&limit=5");
  const documents = useLoad<{ total: number }>("/documents?limit=1");
  const disagreements = useLoad<unknown[]>("/discrepancies");
  const waiting = useLoad<{ total: number }>("/documents?state=RECEIVED&limit=1", (d) => d.total > 0 && 2000);
  const counts: [string, number | undefined, string][] = [
    ["Documents", documents.data?.total, "/documents"], ["Being read", waiting.data?.total, "/documents"],
    ["To check", unclear.data?.total, "/documents"], ["Disagreements", disagreements.data?.length, "/disagreements"],
    ["Open reviews", reviews.data?.length, "/reviews"],
    ["Questions asked", investigations.data?.total, "/"],
  ];
  return (
    <div className="space-y-8">
      <Ask />
      <dl aria-label="Overview" className="flex flex-wrap gap-x-10 gap-y-3 border-y border-line py-4 text-sm">
        {counts.map(([name, count, to]) => (
          <div key={name}><dt className="text-muted">{name}</dt><dd className="text-lg font-semibold tabular-nums">{to === "/" ? count ?? "–" : <Link to={to} className="hover:text-accent">{count ?? "–"}</Link>}</dd></div>
        ))}
      </dl>
      <div className="grid gap-6 lg:grid-cols-[3fr_2fr]">
        <Card title="Recent questions">
          <Loaded of={investigations}>
            {({ items }) => items.length === 0 ? <Empty>No questions yet.</Empty> : (
              <ul className="-my-3 divide-y divide-line">
                {items.map((i) => (
                  <li key={i.id} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-3">
                    <Link to={`/investigations/${i.id}`} className="min-w-0 flex-1 basis-60 font-medium hover:text-accent">{i.question}</Link>
                    <Badge code={i.status ?? i.state} />
                  </li>
                ))}
              </ul>
            )}
          </Loaded>
        </Card>
        <div className="space-y-6">
          <Card title="Waiting for a decision">
            <Loaded of={reviews}>
              {(items) => items.length === 0 ? <Empty>No open review cases.</Empty> : (
                <ul className="space-y-3 text-sm">
                  {items.slice(0, 5).map((r) => (
                    <li key={r.id}>
                      <Link to="/reviews" className="line-clamp-2 font-medium hover:text-accent">{r.summary}</Link>
                      <span className="text-xs text-muted">{when(r.created_at)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Loaded>
          </Card>
          <Card title="Documents to check">
            <Loaded of={unclear}>
              {({ items }) => items.length === 0 ? <Empty>No document has open findings.</Empty> : (
                <ul className="space-y-2 text-sm">
                  {items.map((d) => (
                    <li key={d.id}><Link to={`/documents/${d.id}`} className="font-medium hover:text-accent">{d.title ?? d.filename}{d.version_label && `, ${d.version_label}`}</Link></li>
                  ))}
                </ul>
              )}
            </Loaded>
          </Card>
        </div>
      </div>
    </div>
  );
}

function Ask() {
  const may = useMay();
  const go = useNavigate();
  const { busy, error, run } = useAction();
  // Filled in when someone comes from an earlier answer to ask again or to add what was missing.
  const earlier = useLocation().state as { question: string; context: Context } | null;
  const [question, setQuestion] = useState(earlier?.question ?? "");
  const { document_ids: before = [], ...details } = earlier?.context ?? {};
  const [context, setContext] = useState({ machine_serial: "", part_number: "", revision: "", change_ref: "", product_family: "", as_of_date: "", ...details });
  const [chosen, setChosen] = useState<string[]>(before);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    run(async () => {
      const given = Object.fromEntries(Object.entries(context).filter(([, v]) => v.trim()));
      const made = await post<{ id: string }>("/investigations", { question, context: chosen.length > 0 ? { ...given, document_ids: chosen } : given });
      go(`/investigations/${made.id}`);
    });
  };
  if (!may("investigations:create")) return <p className="text-muted">Your role can read answers but not ask new questions.</p>;
  const set = (name: keyof typeof context) => (e: { target: { value: string } }) =>
    setContext({ ...context, [name]: e.target.value });
  return (
    <form onSubmit={submit} className="space-y-4">
      <label htmlFor="question" className="block text-2xl font-semibold tracking-tight">What do you need to know?</label>
      <textarea id="question" required minLength={5} maxLength={1000} rows={3} value={question}
        onChange={(e) => setQuestion(e.target.value)} className={`${field} text-base`}
        placeholder="Name the part and the machine, for example: can this revision be used on this serial number?" />
      <div className="flex flex-wrap gap-2">
        {EXAMPLES.map((e) => (
          <button key={e} type="button" onClick={() => setQuestion(e)}
            className="rounded-full border border-line bg-surface px-3 py-1 text-left text-xs text-muted hover:text-ink">{e}</button>
        ))}
      </div>
      <details open={earlier !== null} className="rounded-lg border border-line bg-surface px-4 py-3 text-sm">
        <summary className="cursor-pointer font-medium">Add details</summary>
        <div className="mt-3 grid gap-4 sm:grid-cols-3">
          <Field name="Machine serial"><input className={field} value={context.machine_serial} onChange={set("machine_serial")} placeholder="PX40-1642" /></Field>
          <Field name="Part number"><input className={field} value={context.part_number} onChange={set("part_number")} placeholder="SEAL-204" /></Field>
          <Field name="Revision"><input className={field} value={context.revision} onChange={set("revision")} placeholder="B" /></Field>
          <Field name="Change notice"><input className={field} value={context.change_ref} onChange={set("change_ref")} placeholder="ECN-0241" /></Field>
          <Field name="Product"><input className={field} value={context.product_family} onChange={set("product_family")} placeholder="PX-40" /></Field>
          <Field name="As of" hint="Leave empty for today"><input type="date" className={field} value={context.as_of_date} onChange={set("as_of_date")} /></Field>
        </div>
      </details>
      <DocumentChoice chosen={chosen} change={setChosen} />
      <Problem error={error} />
      <Button type="submit" disabled={busy || question.trim().length < 5}>{busy ? "Sending…" : "Investigate"}</Button>
    </form>
  );
}

const MOST = 20;

/** Choose where facts are looked up. Rules and conflicts always use every published document. */
function DocumentChoice({ chosen, change }: { chosen: string[]; change: (ids: string[]) => void }) {
  const [open, setOpen] = useState(chosen.length > 0);
  const documents = useLoad<{ items: DocumentSummary[] }>(open ? "/documents?published=true&limit=100" : null);
  const toggle = (id: string) => change(chosen.includes(id) ? chosen.filter((x) => x !== id) : [...chosen, id]);
  return (
    <details open={open} onToggle={(e) => setOpen(e.currentTarget.open)} className="rounded-lg border border-line bg-surface px-4 py-3 text-sm">
      <summary className="cursor-pointer font-medium">Look only in certain documents{chosen.length > 0 && ` (${chosen.length} chosen)`}</summary>
      {open && (
        <div className="mt-3 space-y-3">
          <p className="text-muted">Facts then come only from these. Whether a part or change fits a machine is still decided with all published documents, so that no disagreement is missed.</p>
          <Loaded of={documents}>
            {({ items }) => items.length === 0 ? <Empty>No document has been published yet.</Empty> : (
              <ul className="grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
                {[...items].sort((a, b) => name(a).localeCompare(name(b))).map((d) => (
                  <li key={d.id} className="flex items-baseline gap-2">
                    <input id={`in-${d.id}`} type="checkbox" checked={chosen.includes(d.id)} disabled={!chosen.includes(d.id) && chosen.length >= MOST} onChange={() => toggle(d.id)} />
                    <label htmlFor={`in-${d.id}`}>{name(d)}{d.status && d.status !== "RELEASED" && <span className="text-muted"> ({words(d.status).toLowerCase()})</span>}</label>
                  </li>
                ))}
              </ul>
            )}
          </Loaded>
          {chosen.length > 0 && <button type="button" onClick={() => change([])} className="font-medium text-accent underline underline-offset-2">Use all documents</button>}
        </div>
      )}
    </details>
  );
}

const name = (d: DocumentSummary) => `${d.title ?? d.filename}${d.version_label ? `, ${d.version_label}` : ""}`;
