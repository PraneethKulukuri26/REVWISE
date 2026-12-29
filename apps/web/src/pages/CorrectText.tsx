import { useState } from "react";
import { type DocumentDetail, type PageDetail, type Piece, post } from "../api";
import { Button, Card, Field, Loaded, Problem, field, useAction, useLoad } from "../ui";
import { PagePicture } from "./EvidenceViewer";

interface Change { page: number; piece: number; text: string; below: boolean; before: string }
type Changes = Record<string, Change>;
const oneLine = (text: string) => text.replace(/[\r\n\t]+/g, " ");
/** Rows needed to show all of a text, because a mistake in a hidden part would be missed. */
const lines = (text: string) => Math.max(1, Math.ceil(text.length / 52));
const key = (page: number, piece: number, below: boolean) => `${page}/${piece}${below ? "/below" : ""}`;

/** Correct what text recognition misread, next to the picture of the page. Every fact is then worked out again. */
export function CorrectText({ document: d, reload }: { document: DocumentDetail; reload: () => void }) {
  const [open, setOpen] = useState(false);
  const [number, setNumber] = useState(d.latest_run.findings.find((f) => f.code === "READ_FROM_SCAN")?.page ?? 1);
  const [changes, setChanges] = useState<Changes>({});
  const [note, setNote] = useState("");
  const { busy, error, run } = useAction();
  const list = Object.values(changes);
  const save = () => run(async () => {
    await post(`/documents/${d.id}/corrections`, {
      run_id: d.latest_run.id, note, changes: list.map(({ page, piece, text, below }) => ({ page, piece, text, below })),
    });
    reload();
  });
  if (!open) {
    return (
      <Card title="Is something misread?" aside={<Button quiet onClick={() => setOpen(true)}>Correct the text</Button>}>
        <p className="text-sm text-muted">Compare the text with the picture of the page and fix what is wrong. The document is then read again with your text.</p>
      </Card>
    );
  }
  return (
    <Card title="Correct the text" aside={
      <nav aria-label="Pages" className="flex flex-wrap gap-1 text-sm">
        {Array.from({ length: d.latest_run.page_count }, (_, i) => i + 1).map((n) => (
          <button key={n} type="button" aria-current={n === number || undefined} onClick={() => setNumber(n)}
            className={`rounded-lg px-2.5 py-1 font-medium ${n === number ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"}`}>
            Page {n}{list.some((c) => c.page === n) && <span aria-label="changed"> •</span>}
          </button>
        ))}
      </nav>}>
      <div className="space-y-5">
        <Page key={number} document={d} number={number} changes={changes} change={setChanges} />
        <div className="space-y-3 border-t border-line pt-4">
          <Field name="Why" hint="Recorded with your name. The file itself and the earlier reading are kept.">
            <input className={field} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} placeholder="Compared with the paper original" />
          </Field>
          <Problem error={error} />
          <Button disabled={busy || list.length === 0 || note.trim().length < 5} onClick={save}>
            {busy ? "Saving…" : `Save ${list.length || ""} ${list.length === 1 ? "correction" : "corrections"}`.replace(/\s+/g, " ")}
          </Button>
        </div>
      </div>
    </Card>
  );
}

function Page({ document: d, number, changes, change }: {
  document: DocumentDetail; number: number; changes: Changes; change: (next: (old: Changes) => Changes) => void;
}) {
  const page = useLoad<PageDetail>(`/documents/${d.id}/pages/${number}?run_id=${d.latest_run.id}`);
  const [active, setActive] = useState<Piece | null>(null);
  const set = (piece: number, below: boolean, before: string, text: string | null) => change((old) => {
    const { [key(number, piece, below)]: _, ...rest } = old;
    // An added line stays while it is empty, so that it does not vanish while someone types.
    if (text === null || (!below && text === before)) return rest;
    return { ...rest, [key(number, piece, below)]: { page: number, piece, text, below, before } };
  });
  return (
    <Loaded of={page}>
      {(p) => !p.pieces ? <p className="text-sm text-muted">This page is not a scan, so its text cannot be misread. If the document itself is wrong, fix the file and upload it again.</p> : (
        <div className="grid items-start gap-5 lg:grid-cols-2">
          <div className="relative lg:sticky lg:top-4">
            <PagePicture path={`/documents/${d.id}/pages/${number}/image?run_id=${d.latest_run.id}`} alt={`Page ${number} as scanned`} />
            {active && p.width && p.height && (
              <span aria-hidden className="pointer-events-none absolute rounded-sm border-2 border-bad" style={{
                left: `calc(${(active.at[0] / p.width) * 100}% - 3px)`, top: `calc(${(active.at[1] / p.height) * 100}% - 3px)`,
                width: `calc(${((active.at[2] - active.at[0]) / p.width) * 100}% + 6px)`, height: `calc(${((active.at[3] - active.at[1]) / p.height) * 100}% + 6px)`,
              }} />
            )}
          </div>
          <ul className="space-y-1.5 text-sm">
            {p.pieces.map((piece, i) => {
              const changed = changes[key(number, i, false)];
              const below = changes[key(number, i, true)];
              return (
                <li key={i}>
                  <div className="flex items-center gap-1.5">
                    <textarea aria-label={`Line ${i + 1}`} rows={lines(changed?.text ?? piece.text)} className={`${field} resize-none py-1.5 ${changed ? "border-warn bg-warn-soft" : ""}`} maxLength={500}
                      value={changed?.text ?? piece.text} placeholder="Nothing was read here" onFocus={() => setActive(piece)}
                      onChange={(e) => set(i, false, piece.text, oneLine(e.target.value))} />
                    <button type="button" aria-label={`Add a line below line ${i + 1}`} title="Add a missing line below" disabled={Boolean(below)}
                      onClick={() => { set(i, true, "", ""); setActive(piece); }} className="rounded-lg border border-line px-2.5 py-1.5 font-semibold text-muted hover:text-ink disabled:opacity-40">+</button>
                  </div>
                  {changed && <p className="mt-0.5 text-xs text-muted">Was: {piece.text || "nothing"} <button type="button" className="text-accent underline underline-offset-2" onClick={() => set(i, false, piece.text, null)}>Undo</button></p>}
                  {!changed && piece.was !== undefined && <p className="mt-0.5 text-xs text-muted">Corrected by hand. Read as: {piece.was || "nothing"}</p>}
                  {below && (
                    <div className="mt-1.5 flex items-center gap-1.5 pl-5">
                      <textarea aria-label={`New line below line ${i + 1}`} autoFocus rows={lines(below.text)} className={`${field} resize-none border-warn bg-warn-soft py-1.5`} maxLength={500} value={below.text}
                        onChange={(e) => set(i, true, "", oneLine(e.target.value))} placeholder="The missing line" />
                      <button type="button" className="text-accent underline underline-offset-2" onClick={() => set(i, true, "", null)}>Remove</button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </Loaded>
  );
}
