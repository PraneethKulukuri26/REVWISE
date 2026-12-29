import { useState } from "react";
import { useMay, useMe } from "../App";
import { type Discrepancy, type Side, post } from "../api";
import { Button, Card, Empty, Field, Loaded, PageTitle, Problem, day, field, useAction, useLoad, when } from "../ui";
import { Sources } from "./EvidenceViewer";

const TOPICS: Record<string, string> = {
  REVISION: "which revision to fit", QUANTITY: "how many are needed", SERIAL_RANGE: "from which machine on it is fitted",
};
const isLate = (d: Discrepancy) => !d.resolved_at && d.due_on !== null && d.due_on < new Date().toLocaleDateString("sv");

/** Late ones first, then the longest known. */
export const inOrder = (all: Discrepancy[]) => [...all].sort((a, b) =>
  Number(isLate(b)) - Number(isLate(a)) || (a.due_on ?? "9").localeCompare(b.due_on ?? "9") || a.part_number.localeCompare(b.part_number));

export function Discrepancies() {
  const me = useMe();
  const may = useMay();
  const [settled, setSettled] = useState(false);
  const [mine, setMine] = useState(false);
  const [told, setTold] = useState<string | null>(null);
  const list = useLoad<Discrepancy[]>(`/discrepancies?resolved=${settled}`);
  const { busy, error, run } = useAction();
  const check = () => run(async () => {
    const r = await post<{ opened: number; closed: number; open: number }>("/discrepancies/check");
    setTold(`Checked. ${r.opened} new, ${r.closed} settled, ${r.open} open.`); list.reload();
  });
  return (
    <>
      <PageTitle aside={may("discrepancies:plan") && <Button quiet disabled={busy} onClick={check}>{busy ? "Checking…" : "Check now"}</Button>}>
        What the documents disagree about
      </PageTitle>
      <div className="space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 text-sm">
          <p className="max-w-3xl text-muted">
            REVWISE compares all current documents whenever one is published, and once a day. An entry closes by itself as soon as the documents agree.
          </p>
          <div className="flex gap-5">
            <label className="flex items-center gap-2"><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} />Only mine</label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={settled} onChange={(e) => setSettled(e.target.checked)} />Show settled</label>
          </div>
        </div>
        <Problem error={error} />
        {told && <p role="status" className="rounded-lg bg-accent-soft px-4 py-3 text-sm">{told}</p>}
        <Loaded of={list}>
          {(all) => {
            const shown = (settled ? all : inOrder(all)).filter((d) => !mine || (d.owner_id !== null && d.owner_id === me?.id));
            return shown.length === 0
              ? <Empty>{mine ? "You have not taken any." : settled ? "Nothing has been settled yet." : "All current documents agree."}</Empty>
              : <div className="space-y-6">{shown.map((d) => <Entry key={d.id} entry={d} reload={list.reload} />)}</div>;
          }}
        </Loaded>
      </div>
    </>
  );
}

function Entry({ entry: d, reload }: { entry: Discrepancy; reload: () => void }) {
  const others = d.sides.filter((s) => !s.differs);
  const more = d.machine_count - d.machines.length;
  return (
    <article aria-label={`${d.part_number}, ${TOPICS[d.attribute] ?? d.attribute}`}>
      <Card title={`${d.part_number}: ${TOPICS[d.attribute] ?? d.attribute}`} aside={
        isLate(d) ? <span className="rounded-full bg-bad-soft px-2 py-0.5 text-xs font-semibold text-bad">Overdue</span>
          : d.resolved_at && <span className="rounded-full bg-good-soft px-2 py-0.5 text-xs font-semibold text-good">Settled {when(d.resolved_at)}</span>}>
        <div className="space-y-5 text-sm">
          <p>
            {d.machine_count === 0 ? "No registered machine is concerned." : `${d.machine_count} registered ${d.machine_count === 1 ? "machine is" : "machines are"} concerned: ${d.machines.join(", ")}${more > 0 ? ` and ${more} more` : ""}.`}{" "}
            <span className="text-muted">Known since {when(d.first_seen_at)}.</span>
          </p>
          <Sides title="Look here first" hint="These differ from the highest-ranked source. That alone does not make them wrong." sides={d.sides.filter((s) => s.differs)} />
          <Sides title="Compared with" sides={others} />
          {!d.resolved_at ? <Plan key={d.id} entry={d} reload={reload} /> : (d.owner || d.note) && (
            <p className="text-muted">{[d.owner && `Taken care of by ${d.owner}.`, d.note].filter(Boolean).join(" ")}</p>
          )}
        </div>
      </Card>
    </article>
  );
}

const place = (p: Side["places"][number]) => p.row ? `Row ${p.row}` : [p.procedure, p.step && `step ${p.step}`, `page ${p.page}`].filter(Boolean).join(", ");

function Sides({ title, hint, sides }: { title: string; hint?: string; sides: Side[] }) {
  if (sides.length === 0) return null;
  return (
    <section>
      <h3 className="font-semibold">{title}</h3>
      {hint && <p className="text-xs text-muted">{hint}</p>}
      <table className="mt-1.5 w-full table-fixed text-left" aria-label={title}>
        <tbody>
          {sides.map((s, n) => (
            <tr key={n} className="border-b border-line align-top last:border-0">
              <td className="w-2/5 py-2 pr-4">{s.document}</td>
              <td className="w-1/4 py-2 pr-4 font-semibold">{s.says.charAt(0).toUpperCase() + s.says.slice(1)}</td>
              <td className="py-2"><Sources ids={[...new Map(s.places.map((p) => [place(p), p.evidence_id])).values()]} names={Object.fromEntries(s.places.map((p) => [p.evidence_id, place(p)]))} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Plan({ entry: d, reload }: { entry: Discrepancy; reload: () => void }) {
  const me = useMe();
  const may = useMay();
  const { busy, error, run } = useAction();
  const [due, setDue] = useState(d.due_on ?? "");
  const [note, setNote] = useState(d.note ?? "");
  const mine = d.owner_id !== null && d.owner_id === me?.id;
  const save = (body: Record<string, unknown>) => run(async () => { await post(`/discrepancies/${d.id}`, body); reload(); });
  const owner = d.owner_id ? `Taken care of by ${mine ? "you" : d.owner ?? "someone"}.` : "Nobody takes care of this yet.";
  if (!may("discrepancies:plan")) {
    return <p className="border-t border-line pt-4 text-muted">{[owner, d.due_on && `Due ${day(d.due_on)}.`, d.note].filter(Boolean).join(" ")}</p>;
  }
  const changed = due !== (d.due_on ?? "") || note.trim() !== (d.note ?? "");
  return (
    <div className="space-y-3 border-t border-line pt-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="font-medium">{owner}</p>
        <Button quiet disabled={busy} onClick={() => save({ mine: !mine })}>{mine ? "Give it back" : d.owner_id ? "Take over" : "I'll take care of it"}</Button>
      </div>
      <div className="grid gap-4 sm:grid-cols-[12rem_1fr]">
        <Field name="Due"><input type="date" className={field} value={due} onChange={(e) => setDue(e.target.value)} /></Field>
        <Field name="Plan"><input className={field} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} placeholder="For example: correct step 3 in the next manual" /></Field>
      </div>
      <Problem error={error} />
      {changed && <Button disabled={busy} onClick={() => save({ due_on: due || null, note })}>Save the plan</Button>}
    </div>
  );
}
