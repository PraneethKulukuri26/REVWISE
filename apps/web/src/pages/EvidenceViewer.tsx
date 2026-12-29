import { type ReactNode, createContext, useContext, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { type EvidenceContext, picture } from "../api";
import { Badge, Loaded, Problem, day, useLoad } from "../ui";

const Open = createContext<(id: string) => void>(() => {});
export const useEvidence = () => useContext(Open);

export function EvidenceProvider({ children }: { children: ReactNode }) {
  const [id, setId] = useState<string | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (id && !dialog.current?.open) dialog.current?.showModal(); }, [id]);
  return (
    <Open value={setId}>
      {children}
      <dialog ref={dialog} aria-label="Evidence" onClose={() => setId(null)}
        onClick={(e) => { if (e.target === dialog.current) dialog.current?.close(); }}
        className="m-0 ml-auto h-dvh max-h-none w-full max-w-2xl bg-surface text-ink backdrop:bg-black/40">
        {id && <Viewer key={id} id={id} close={() => dialog.current?.close()} />}
      </dialog>
    </Open>
  );
}

function Viewer({ id, close }: { id: string; close: () => void }) {
  const context = useLoad<EvidenceContext>(`/evidence/${id}/context`);
  return (
    <div className="flex min-h-full flex-col">
      <div className="sticky top-0 flex justify-end border-b border-line bg-surface px-5 py-3">
        <button type="button" onClick={close} className="text-sm font-semibold text-accent">Close</button>
      </div>
      <div className="space-y-4 p-5">
        <Loaded of={context}>
          {(c) => (
            <>
              <div>
                <h2 className="text-lg font-semibold">{c.title}{c.version_label && `, ${c.version_label}`}</h2>
                <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted">
                  {c.status && <Badge code={c.status} />}
                  {c.issued_at && <span>Issued {day(c.issued_at)}</span>}
                  <span>{c.sheet_name ? `Sheet ${c.sheet_name}` : c.rows ? "Table" : `Page ${c.page}`}{c.row && `, row ${c.row}`}</span>
                  <Link onClick={close} to={`/documents/${c.document_id}`} className="text-accent underline underline-offset-2">Open document</Link>
                </p>
              </div>
              {!c.rows && <blockquote className="border-l-4 border-accent pl-4">{c.quote}</blockquote>}
              {c.has_image && <PagePicture path={`/evidence/${id}/image`} alt={`Page ${c.page} with the quote framed`} />}
              {c.rows && <Rows rows={c.rows} cited={c.row} />}
              {!c.has_image && !c.rows && <p className="text-sm text-muted">There is no picture of this page.</p>}
            </>
          )}
        </Loaded>
      </div>
    </div>
  );
}

export function PagePicture({ path, alt }: { path: string; alt: string }) {
  const [source, setSource] = useState<string | null>(null);
  const [error, setError] = useState<Error | null>(null);
  useEffect(() => {
    const stop = new AbortController();
    let made: string | null = null;
    picture(path, stop.signal).then((url) => {
      if (stop.signal.aborted) URL.revokeObjectURL(url); else { made = url; setSource(url); }
    }).catch((problem) => { if (!stop.signal.aborted) setError(problem); });
    return () => { stop.abort(); if (made) URL.revokeObjectURL(made); };
  }, [path]);
  if (error) return <Problem error={error} />;
  if (!source) return <p role="status" className="text-sm text-muted">Loading the page…</p>;
  return <img src={source} alt={alt} className="w-full rounded border border-line bg-white" />;
}

export function Rows({ rows, cited }: { rows: [number, string[]][]; cited?: number | null }) {
  const here = useRef<HTMLTableRowElement>(null);
  useEffect(() => here.current?.scrollIntoView?.({ block: "center" }), []);
  return (
    <div className="overflow-x-auto rounded border border-line">
      <table className="w-full text-left text-xs">
        <tbody>
          {rows.map(([number, cells]) => (
            <tr key={number} ref={number === cited ? here : undefined}
              aria-current={number === cited || undefined}
              className={number === cited ? "bg-warn-soft font-semibold text-warn" : "border-b border-line"}>
              <th scope="row" className="px-2 py-1.5 font-normal text-muted">{number}</th>
              {cells.slice(1).every((cell) => !cell)
                ? <td colSpan={cells.length} className="px-2 py-1.5">{cells[0]}</td>
                : cells.map((cell, i) => <td key={i} className="px-2 py-1.5 whitespace-nowrap">{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Buttons that open the places in the documents behind a statement. */
export function Sources({ ids, names }: { ids: string[]; names?: Record<string, string> }) {
  const open = useEvidence();
  return (
    <span className="inline-flex flex-wrap gap-1.5">
      {ids.map((id, i) => (
        <button key={id} type="button" onClick={() => open(id)}
          className="rounded border border-line px-2 py-0.5 text-xs font-medium text-accent hover:bg-accent-soft">
          {names?.[id] ?? `Source ${i + 1}`}
        </button>
      ))}
    </span>
  );
}
