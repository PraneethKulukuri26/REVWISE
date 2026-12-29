import { type DocumentDetail, type ReleaseResult, type ToUpdate } from "../api";
import { Button, Card, Problem, day, label, useLoad, words } from "../ui";
import { Sources } from "./EvidenceViewer";
import { WhereUsed } from "./Impact";

/** A notice that is in force already is covered by the list of disagreements. */
export const isPlanned = (d: DocumentDetail) =>
  !d.published || d.status !== "RELEASED" || (d.effective_at ?? "") > new Date().toLocaleDateString("sv");

const first = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
const place = (e: ToUpdate["items"][number]["evidence"][number]) =>
  e.row ? `Row ${e.row}` : [e.procedure, e.step && `step ${e.step}`, `page ${e.page}`].filter(Boolean).join(", ");
const machines = (i: ToUpdate["items"][number]) =>
  i.machine_count === 0 ? "No registered machine yet" : `${i.machines.join(", ")}${i.machine_count > i.machines.length ? ` and ${i.machine_count - i.machines.length} more` : ""}`;

/** Before a change comes into force: what would no longer be right? Worked out by the rules, without a model. */
export function ReleaseCheck({ document: d }: { document: DocumentDetail }) {
  const { data: r, error } = useLoad<ReleaseResult>(`/documents/${d.id}/release-check`);
  if (error) return <Card title="If this change were released"><Problem error={error} /></Card>;
  if (!r) return <Card title="If this change were released"><p role="status" className="text-sm text-muted">Checking all documents…</p></Card>;
  const save = () => {
    const url = URL.createObjectURL(new Blob([asList(r)], { type: "text/markdown" }));
    Object.assign(document.createElement("a"), { href: url, download: `${r.change_ref ?? "change"}-before-release.md` }).click();
    URL.revokeObjectURL(url);
  };
  return (
    <Card title="If this change were released" aside={r.to_update.length > 0 && <Button quiet onClick={save}>Download the list</Button>}>
      <div className="space-y-6 text-sm">
        <p>
          {r.ready ? <span className="font-semibold text-good">✓ All other documents already fit this change.</span>
            : r.problems.length > 0 ? <span className="font-semibold text-bad">It cannot be released yet.</span>
              : <span className="font-semibold text-warn">{r.to_update.length} {r.to_update.length === 1 ? "document has" : "documents have"} to be updated first.</span>}{" "}
          <span className="text-muted">
            {r.checked_for && `Checked as if approved and in force on ${day(r.checked_for)}${r.effective_date ? "" : ", because the notice gives no valid date"}. `}Nothing was changed.
          </span>
        </p>
        {r.problems.length > 0 && <ul className="list-disc space-y-1 pl-5">{r.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
        {r.to_update.map((u) => (
          <section key={u.document_id} aria-label={u.document}>
            <h3 className="font-semibold">{u.document}</h3>
            <div className="overflow-x-auto">
              <table className="mt-1 w-full min-w-2xl table-fixed text-left">
                <thead><tr className="border-b border-line text-muted">{[["Part", "w-28"], ["Says now", "w-44"], ["Should then", "w-44"], ["For", ""], ["Where", "w-36"]].map(([h, width]) => <th key={h} className={`pb-1.5 pr-4 font-medium ${width}`}>{h}</th>)}</tr></thead>
                <tbody>
                  {u.items.map((i, n) => (
                    <tr key={n} className="border-b border-line align-top last:border-0">
                      <td className="py-2 pr-4 whitespace-nowrap font-medium">{i.part_number}</td>
                      <td className="py-2 pr-4">{first(i.says)}</td>
                      <td className="py-2 pr-4 font-semibold">{should(i.expected)}</td>
                      <td className="py-2 pr-4 text-muted">{machines(i)}</td>
                      <td className="py-2"><Sources ids={[...new Map(i.evidence.map((e) => [place(e), e.id])).values()]} names={Object.fromEntries(i.evidence.map((e) => [e.id, place(e)]))} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ))}
        {r.settled.length > 0 && <p>It would settle: {r.settled.map((s) => `${s.part_number} ${words(s.about).toLowerCase()}`).join(", ")}.</p>}
        {r.change_ref && <p>{r.machines.length === 0 ? "No registered machine is covered." : `It covers ${r.machines.length} registered ${r.machines.length === 1 ? "machine" : "machines"}: ${r.machines.join(", ")}.`}</p>}
        {r.changes.length > 0 && (
          <details>
            <summary className="cursor-pointer font-medium">Where the changed parts are used</summary>
            <div className="mt-3 space-y-4">{r.changes.map((c) => <WhereUsed key={c.part_number} part={c} />)}</div>
          </details>
        )}
      </div>
    </Card>
  );
}

const should = (expected: string[]) => first(expected.join(" or "));

/** The to-do list as a file, for the people who maintain the documents. */
export function asList(r: ReleaseResult): string {
  const plain = (text: string) => text.replace(/[\\`*_<>|#[\]]/g, "\\$&").replace(/\s+/g, " ");
  const head = `# Before ${r.change_ref} is released\n\nStatus: ${label(r.status ?? "")}. Checked for ${r.checked_for}. This is a preview, not a release.`;
  return `${head}\n\n${r.to_update.map((u) => `## ${plain(u.document)}\n\n${u.items.map((i) =>
    `- [ ] ${i.part_number}: says "${plain(i.says)}", should then: ${i.expected.join(" or ")}. For: ${machines(i)}. ${i.evidence.map(place).join("; ")}`).join("\n")}`).join("\n\n")}\n`;
}
