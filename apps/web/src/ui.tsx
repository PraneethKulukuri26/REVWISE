import { type ButtonHTMLAttributes, type ReactNode, useCallback, useEffect, useState } from "react";
import { ApiError, get } from "./api";

export function useLoad<T>(path: string | null, again?: (data: T) => number | false) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [turn, setTurn] = useState(0);
  const reload = useCallback(() => setTurn((n) => n + 1), []);
  useEffect(() => { setData(null); setError(null); }, [path]);
  useEffect(() => {
    if (!path) return;
    const stop = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    get<T>(path, stop.signal).then((loaded) => {
      if (stop.signal.aborted) return;
      setData(loaded); setError(null);
      const wait = again?.(loaded);
      if (wait) timer = setTimeout(reload, wait);
    }).catch((problem) => { if (!stop.signal.aborted) setError(problem); });
    return () => { stop.abort(); clearTimeout(timer); };
    // `again` only decides about polling, so a new function must not cause a new request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, turn, reload]);
  return { data, error, reload };
}

/** Run an action once at a time and keep its error for display. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  const run = async (action: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setError(null);
    try { await action(); } catch (problem) { setError(problem as Error); } finally { setBusy(false); }
  };
  return { busy, error, run };
}

const TONES = {
  good: "bg-good-soft text-good", warn: "bg-warn-soft text-warn", bad: "bg-bad-soft text-bad",
  idle: "bg-idle-soft text-idle",
};
type Tone = keyof typeof TONES;
const LABELS: Record<string, [Tone, string, string]> = {
  CONFIRMED: ["good", "✓", "Confirmed"],
  REVIEW_REQUIRED: ["warn", "!", "Review required"],
  INSUFFICIENT_EVIDENCE: ["idle", "?", "Not enough evidence"],
  NOT_APPLICABLE: ["idle", "–", "Does not apply"],
  PROCESSING_ERROR: ["bad", "×", "Failed"],
  RECEIVED: ["idle", "…", "Being read"], READY: ["good", "✓", "Read"],
  QUEUED: ["idle", "…", "Waiting"], RUNNING: ["idle", "…", "Investigating"], FAILED: ["bad", "×", "Failed"],
  PENDING: ["warn", "!", "Waiting for a decision"], NEEDS_INFO: ["warn", "?", "Needs information"],
  APPROVED: ["good", "✓", "Approved"], REJECTED: ["bad", "×", "Rejected"],
  RELEASED: ["good", "✓", "Released"], DRAFT: ["warn", "!", "Draft"], SUPERSEDED: ["idle", "–", "Superseded"],
};
export const words = (code: string) => {
  const text = code.toLowerCase().replaceAll("_", " ").replace(/\bbom\b/, "BOM");
  return text.charAt(0).toUpperCase() + text.slice(1);
};
export const label = (code: string) => LABELS[code]?.[2] ?? words(code);

export function Badge({ code, large }: { code: string; large?: boolean }) {
  const [tone, mark, text] = LABELS[code] ?? ["idle", "·", words(code)];
  const size = large ? "px-3 py-1 text-sm" : "px-2 py-0.5 text-xs";
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full font-semibold ${size} ${TONES[tone]}`}>
      <span aria-hidden>{mark}</span>{text}
    </span>
  );
}

export function Card({ title, aside, children }: { title?: ReactNode; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-line bg-surface">
      {title && (
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-5 py-3">
          <h2 className="font-semibold">{title}</h2>{aside}
        </header>
      )}
      <div className="p-5">{children}</div>
    </section>
  );
}

export function Button({ quiet, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { quiet?: boolean }) {
  const look = quiet
    ? "border border-line bg-surface text-ink hover:bg-bg"
    : "bg-accent text-on-accent hover:opacity-90";
  return (
    <button type="button" {...rest}
      className={`rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50 ${look} ${rest.className ?? ""}`} />
  );
}

export const field = "w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm placeholder:text-muted";

export function Field({ name, hint, children }: { name: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium">{name}</span>{children}
      {hint && <span className="mt-1 block text-xs text-muted">{hint}</span>}
    </label>
  );
}

export function Problem({ error }: { error: Error | null }) {
  if (!error) return null;
  const problems = error instanceof ApiError ? error.problems : [];
  return (
    <div role="alert" className="rounded-lg bg-bad-soft px-4 py-3 text-sm text-bad">
      <p className="font-semibold">{error.message}</p>
      {problems.length > 0 && (
        <ul className="mt-1 list-disc pl-5">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
      )}
    </div>
  );
}

export function Loaded<T>({ of, children }: { of: { data: T | null; error: Error | null }; children: (data: T) => ReactNode }) {
  if (of.error && !of.data) return <Problem error={of.error} />;
  if (!of.data) return <p role="status" className="py-6 text-sm text-muted">Loading…</p>;
  return <>{children(of.data)}</>;
}

const NAME = /\b(?:[A-Z]{2,}\d*-\d+|Revision \w+)\b/g;
/** Text in which part numbers, serials and revisions never break across lines. */
export function Text({ children }: { children: string }) {
  const parts: ReactNode[] = [];
  let end = 0;
  for (const match of children.matchAll(NAME)) {
    parts.push(children.slice(end, match.index), <span key={match.index} className="whitespace-nowrap">{match[0]}</span>);
    end = match.index + match[0].length;
  }
  return <>{parts}{children.slice(end)}</>;
}

export const Empty = ({ children }: { children: ReactNode }) => (
  <p className="py-4 text-sm text-muted">{children}</p>
);

export function PageTitle({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
      <h1 className="max-w-3xl text-2xl font-semibold tracking-tight text-balance">{children}</h1>{aside}
    </div>
  );
}

export const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "–";
export const day = (iso: string | null) =>
  iso ? new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { dateStyle: "medium" }) : "–";
