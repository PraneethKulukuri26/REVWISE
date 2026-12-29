import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useMay, useMe } from "../App";
import { type Draft, type Investigation, type Review, type ReviewEvent, type ReviewState, post } from "../api";
import { Badge, Button, Card, Empty, Field, Loaded, PageTitle, Problem, field, useAction, useLoad, when, words } from "../ui";
import { ConflictTable } from "./InvestigationPage";
import { SlackMessage } from "./SlackMessage";

export function Reviews() {
  const { hash } = useLocation();
  const [all, setAll] = useState(Boolean(hash));
  const [mine, setMine] = useState(false);
  const reviews = useLoad<Review[]>(mine ? "/reviews?assigned=me" : "/reviews");
  const isOpen = (r: Review) => r.state === "PENDING" || r.state === "NEEDS_INFO";
  useEffect(() => {
    if (reviews.data && hash) document.getElementById(hash.slice(1))?.scrollIntoView?.();
  }, [reviews.data, hash]);
  return (
    <>
      <PageTitle aside={
        <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
          <label className="flex items-center gap-2"><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} />Only mine</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />Show decided cases</label>
        </div>}>
        Engineering reviews
      </PageTitle>
      <Loaded of={reviews}>
        {(items) => {
          const shown = items.filter((r) => all || isOpen(r));
          return shown.length === 0
            ? <Empty>Nothing is waiting. Cases appear here when documents disagree and someone opens a review.</Empty>
            : <div className="space-y-6">{shown.map((r) => <Case key={r.id} review={r} reload={reviews.reload} first={r.id === (hash.slice(1) || shown[0]!.id)} />)}</div>;
        }}
      </Loaded>
    </>
  );
}

function Case({ review: r, reload, first }: { review: Review; reload: () => void; first: boolean }) {
  const [open, setOpen] = useState(first);
  const investigation = useLoad<Investigation>(open ? `/investigations/${r.investigation_id}` : null);
  return (
    <article id={r.id}>
      <Card title={investigation.data?.question ?? r.summary} aside={<Badge code={r.state} />}>
        <div className="space-y-5">
          <Assignee review={r} reload={reload} />
          <p>{r.summary}</p>
          {!open ? <Button quiet onClick={() => setOpen(true)}>Show the evidence</Button> : (
            <Loaded of={investigation}>
              {(i) => (
                <div className="space-y-4">
                  {i.answer?.conflicts.map((c) => <ConflictTable key={c.id} conflict={c} evidence={i.answer!.evidence} />)}
                  <Link to={`/investigations/${i.id}`} className="text-sm font-medium text-accent underline underline-offset-2">Open the investigation</Link>
                </div>
              )}
            </Loaded>
          )}
          {r.reason && <p className="text-sm"><span className="font-semibold">{words(r.state)}</span> {when(r.decided_at)}: {r.reason}</p>}
          <Decide review={r} reload={reload} />
          <History key={`${r.state} ${r.assignee_id}`} id={r.id} />
        </div>
      </Card>
    </article>
  );
}

function Assignee({ review: r, reload }: { review: Review; reload: () => void }) {
  const me = useMe();
  const may = useMay();
  const { busy, error, run } = useAction();
  const mine = r.assignee_id !== null && r.assignee_id === me?.id;
  const set = (assigned: boolean) => run(async () => { await post(`/reviews/${r.id}/assignment`, { assigned }); reload(); });
  const open = r.state === "PENDING" || r.state === "NEEDS_INFO";
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-muted">
        <p>
          Opened {when(r.created_at)} by {r.people[r.created_by] ?? "someone"}. Priority {r.priority.toLowerCase()}.{" "}
          <span className="font-medium text-ink">{r.assignee_id ? `Assigned to ${mine ? "you" : r.people[r.assignee_id] ?? "someone"}.` : "Not assigned."}</span>
        </p>
        {open && may("reviews:decide") && (
          <Button quiet disabled={busy} onClick={() => set(!mine)}>{mine ? "Give it back" : r.assignee_id ? "Take over" : "Take this case"}</Button>
        )}
      </div>
      <Problem error={error} />
    </div>
  );
}

function History({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const events = useLoad<ReviewEvent[]>(open ? `/reviews/${id}/history` : null);
  return (
    <details className="text-sm" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">History</summary>
      {open && (
        <Loaded of={events}>
          {(all) => (
            <ul className="mt-2 space-y-1">
              {all.map((e, n) => (
                <li key={n}>{words(e.action.split(".")[1] ?? e.action)} by {e.actor} <span className="text-muted">{when(e.created_at)}{e.detail.reason ? `: ${String(e.detail.reason)}` : ""}</span></li>
              ))}
            </ul>
          )}
        </Loaded>
      )}
    </details>
  );
}

function Decide({ review: r, reload }: { review: Review; reload: () => void }) {
  const may = useMay();
  const { busy, error, run } = useAction();
  const [reason, setReason] = useState("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const decide = (decision: ReviewState) => run(async () => {
    await post(`/reviews/${r.id}/decisions`, { decision, reason }); setReason(""); reload();
  });
  if (r.state === "APPROVED" && may("comms:draft")) {
    const d = draft?.draft as { notice: string; subject: string; decision: string; documents: string[] } | undefined;
    return (
      <div className="space-y-3">
        <Button quiet disabled={busy} onClick={() => run(async () => setDraft(await post<Draft>(`/reviews/${r.id}/notification`)))}>Draft a dealer notification</Button>
        <Problem error={error} />
        {d && (
          <div className="space-y-2 rounded-lg border border-line p-4 text-sm">
            <p className="font-semibold text-warn">{d.notice}</p><p className="font-semibold">{d.subject}</p><p>{d.decision}</p>
            <p className="text-muted">Based on: {d.documents.join("; ")}</p>
          </div>
        )}
        <SlackMessage reviewId={r.id} />
      </div>
    );
  }
  if (r.state === "APPROVED" || r.state === "REJECTED") return null;
  if (!may("reviews:decide")) return <p className="text-sm text-muted">An administrator decides this case.</p>;
  const ready = !busy && reason.trim().length >= 5;
  return (
    <div className="space-y-3 border-t border-line pt-4">
      <Field name="Decision and reason" hint="This is recorded with your name. It does not change any document.">
        <textarea className={field} rows={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} />
      </Field>
      <Problem error={error} />
      <div className="flex flex-wrap gap-3">
        <Button disabled={!ready} onClick={() => decide("APPROVED")}>Approve</Button>
        <Button quiet disabled={!ready} onClick={() => decide("REJECTED")}>Reject</Button>
        <Button quiet disabled={!ready} onClick={() => decide("NEEDS_INFO")}>Ask for information</Button>
      </div>
    </div>
  );
}
