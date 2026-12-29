import { type Affected, type Impact } from "../api";
import { Card, day, label, useLoad, words } from "../ui";
import { ConflictTable } from "./InvestigationPage";
import { Sources } from "./EvidenceViewer";

const range = (from: string | null, to: string | null) => (!from && !to ? "All machines" : `${from ?? "First"} to ${to ?? "latest"}`);

/** What a published change notice touches, worked out by the rules without a language model. */
export function ChangeImpact({ documentId }: { documentId: string }) {
  const { data } = useLoad<Impact>(`/documents/${documentId}/impact`);
  if (!data) return null; // not published yet, or nothing to show
  return (
    <Card title="What this change affects">
      <div className="space-y-6 text-sm">
        <p>
          {words(data.status)}, in force from {day(data.effective_date)}.{" "}
          {data.machines.length === 0 ? "No registered machine is covered." : `Registered machines covered: ${data.machines.join(", ")}.`}
        </p>
        {data.changes.map((c) => (
          <section key={c.part_number} className="space-y-3">
            <h3 className="font-semibold">
              {c.part_number}: Revision {c.from_revision} becomes Revision {c.to_revision}, {range(c.serial_from, c.serial_to)}
              {c.excluded.length > 0 && `, except ${c.excluded.map(([a, b]) => `${a} to ${b}`).join(", ")}`}
            </h3>
            <WhereUsed part={c} />
            {c.conflicts.length > 0 && (
              <p className="text-warn">Current documents disagree about: {c.conflicts.map((x) => words(x.about).toLowerCase()).join(", ")}.</p>
            )}
          </section>
        ))}
      </div>
    </Card>
  );
}

export function WhereUsed({ part, sources = true }: { part: Affected; sources?: boolean }) {
  const cell = "py-2 pr-4 align-top";
  const rows = [
    ...part.procedures.flatMap((p) => [
      ...p.steps.map((s) => ({ key: `${p.procedure}-${s.step}-${s.use}`, where: `${p.procedure}${p.title ? `, ${p.title}` : ""}`, use: `Step ${s.step}: ${words(s.use).toLowerCase()}`, revision: s.revision, id: s.evidence_id })),
      ...(p.calls ?? []).map((c) => ({ key: `${p.procedure}-${c}`, where: p.procedure, use: `Sends the technician to ${c}`, revision: null, id: null })),
    ]),
    ...part.listed_in.map((x) => ({ key: x.evidence_id, where: x.document, use: `Listed for ${x.serial_from || x.serial_to ? range(x.serial_from, x.serial_to) : "all machines"}${x.quantity ? `, quantity ${x.quantity}` : ""}`, revision: x.revision, id: x.evidence_id })),
  ];
  if (rows.length === 0) return <p className="text-muted">No current procedure, catalog or BOM names {part.part_number}.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm" aria-label={`Where ${part.part_number} is used`}>
        <thead><tr className="border-b border-line text-muted">
          <th className="pb-2 pr-4 font-medium">Procedure or list</th><th className="pb-2 pr-4 font-medium">Use</th>
          <th className="pb-2 pr-4 font-medium">Revision</th>{sources && <th className="pb-2 font-medium">Source</th>}
        </tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key} className="border-b border-line last:border-0">
              <td className={`${cell} font-medium`}>{r.where}</td><td className={cell}>{r.use}</td><td className={cell}>{r.revision ?? "–"}</td>
              {sources && <td className="py-2">{r.id && <Sources ids={[r.id]} names={{ [r.id]: "Open" }} />}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export interface ReportBody {
  title: string; notice: string; investigation_id: string; workspace: string; requested_by: string; requested_at: string; status: string; as_of_date: string;
  required_approver: string | null; question: string; context: Record<string, string>;
  summary: { summary: string; recommended_next_action: string; missing_information: string[]; assumptions: string[] };
  findings: { text: string; evidence_ids: string[] }[]; conflicts: Impact["changes"][number]["conflicts"];
  affected: (Affected & { revisions: { revision: string; status: string }[] })[];
  evidence: { id: string; document: string; page: number; row?: number; quote: string }[];
  trace: {
    model: string; prompt_version: string; rule_set_version: string; authority_policy_version: string; review_case_id: string | null;
    audit_events: { id: string; action: string; at: string }[];
    rule_results: { id: string; asked: Record<string, string>; status: string; summary: string | null;
      change_notices: { change_ref: string; applicability: string; checks: { name: string; met: boolean | null; detail: string }[] }[] }[];
    tool_calls: { id: string; tool: string; error: boolean }[];
  };
}

const place = (e: { document: string; page: number; row?: number }) => `${e.document}, ${e.row ? `row ${e.row}` : `page ${e.page}`}`;

export function Report({ report: r }: { report: ReportBody }) {
  return (
    <div className="space-y-6 text-sm">
      <p className="font-semibold text-warn">{r.notice}</p>
      <dl className="grid gap-x-6 gap-y-1 sm:grid-cols-[max-content_1fr]">
        <dt className="text-muted">Workspace</dt><dd>{r.workspace}</dd>
        <dt className="text-muted">Outcome</dt><dd>{label(r.status)}</dd>
        <dt className="text-muted">Valid for</dt><dd>{day(r.as_of_date)}</dd>
        {r.required_approver && <><dt className="text-muted">Approval by</dt><dd>{words(r.required_approver)}</dd></>}
        <dt className="text-muted">Checked with</dt>
        <dd>{r.trace.tool_calls.length} steps, {r.trace.rule_set_version}, {r.trace.authority_policy_version}, {r.trace.model}</dd>
      </dl>
      <p className="text-base">{r.summary.summary}</p>
      {r.affected.map((a) => (
        <section key={a.part_number} className="space-y-2">
          <h3 className="font-semibold">Where {a.part_number} is used</h3>
          <p className="text-muted">Revisions: {a.revisions.map((x) => `${x.revision} (${words(x.status).toLowerCase()})`).join(", ")}</p>
          <WhereUsed part={a} />
        </section>
      ))}
      {r.conflicts.map((c) => <ConflictTable key={c.id} conflict={c} evidence={r.evidence} />)}
      {r.trace.rule_results.length > 0 && (
        <section className="space-y-2">
          <h3 className="font-semibold">What the rules decided</h3>
          <ul className="space-y-3">
            {r.trace.rule_results.map((x) => (
              <li key={x.id}>
                <p>{Object.values(x.asked).join(" · ")}: <span className="font-semibold">{label(x.status)}</span>{x.summary && `. ${x.summary}`}</p>
                {x.change_notices.map((n) => (
                  <p key={n.change_ref} className="text-muted">{n.change_ref} {words(n.applicability).toLowerCase()}: {n.checks.map((k) => k.detail).join("; ")}</p>
                ))}
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className="space-y-2">
        <h3 className="font-semibold">Evidence</h3>
        <ul className="space-y-2">{r.evidence.map((e) => <li key={e.id}><span className="font-medium">{place(e)}:</span> {e.quote}</li>)}</ul>
      </section>
    </div>
  );
}

/** The report as a Markdown file that can be read, printed or attached anywhere. */
export function asMarkdown(r: ReportBody): string {
  const plain = (text: string) => text.replace(/[\\`*_<>|#[\]]/g, "\\$&").replace(/\s+/g, " ");
  const list = (items: string[]) => (items.length ? items.map((i) => `- ${i}`).join("\n") : "None.");
  const cited = (ids: string[]) => r.evidence.filter((e) => ids.includes(e.id)).map(place).join("; ");
  const parts: [string, string][] = [
    ["Question", [plain(r.question), ...Object.entries(r.context).map(([k, v]) => `- ${words(k)}: ${plain(v)}`)].join("\n\n")],
    ["Outcome", `**${label(r.status)}**, valid for ${r.as_of_date}.${r.required_approver ? ` Approval by: ${words(r.required_approver)}.` : ""}`],
    ["Summary", plain(r.summary.summary)],
    ["Findings", list(r.findings.map((f) => `${plain(f.text)} (${plain(cited(f.evidence_ids))})`))],
    ["Affected parts, procedures and lists", list(r.affected.flatMap((a) => [
      `**${a.part_number}**, revisions ${a.revisions.map((x) => `${x.revision} (${words(x.status).toLowerCase()})`).join(", ")}`,
      ...a.procedures.map((p) => `${p.procedure}: ${[...p.steps.map((s) => `step ${s.step} ${words(s.use).toLowerCase()} ${s.revision ? `Revision ${s.revision}` : "the part"}`), ...(p.calls ?? []).map((c) => `sends the technician to ${c}`)].join("; ")}`),
      ...a.listed_in.map((x) => `${plain(x.document)}: Revision ${x.revision ?? "not stated"}, ${range(x.serial_from, x.serial_to)}`)]))],
    ["Conflicts", list(r.conflicts.flatMap((c) => c.statements.map((s) => `${c.part_number}, ${words(c.about).toLowerCase()}: ${plain(s.document)} says "${plain(s.says)}" (${plain(cited(s.evidence_ids))})`)))],
    ["Missing information", list(r.summary.missing_information.map(plain))],
    ["What the rules decided", list(r.trace.rule_results.flatMap((x) => [
      `${Object.values(x.asked).map(plain).join(", ")}: ${label(x.status)}${x.summary ? `. ${plain(x.summary)}` : ""}`,
      ...x.change_notices.map((n) => `${n.change_ref} ${words(n.applicability).toLowerCase()}: ${n.checks.map((k) => plain(k.detail)).join("; ")}`)]))],
    ["Next step", plain(r.summary.recommended_next_action) || "None."],
    ["Evidence", list(r.evidence.map((e) => `${plain(place(e))}: "${plain(e.quote)}" (${e.id})`))],
    ["How it was made", list([
      `Workspace ${plain(r.workspace)}`, `Investigation ${r.investigation_id}, asked ${r.requested_at} by ${r.requested_by}`, `Review case: ${r.trace.review_case_id ?? "none"}`,
      `Model ${r.trace.model}, instructions ${r.trace.prompt_version}, rules ${r.trace.rule_set_version}, source policy ${r.trace.authority_policy_version}`,
      ...r.trace.tool_calls.map((t) => `${t.tool}${t.error ? " (failed)" : ""}, ${t.id}`),
      ...r.trace.audit_events.map((e) => `Audit: ${e.action}, ${e.at}, ${e.id}`)])],
  ];
  return `# ${r.title}\n\n**${r.notice}**\n\n${parts.map(([title, text]) => `## ${title}\n\n${text}`).join("\n\n")}\n`;
}
