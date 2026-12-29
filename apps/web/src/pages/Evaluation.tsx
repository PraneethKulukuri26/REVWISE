import { useState } from "react";
import { useMay } from "../App";
import { type BenchmarkCase, type BenchmarkDetail, type BenchmarkRun, type Share, post } from "../api";
import { Badge, Button, Card, Empty, Field, Loaded, PageTitle, Problem, Text, field, label, useAction, useLoad, when, words } from "../ui";

const PROVIDERS: Record<string, string> = {
  rules: "Rules only, no language model", ollama: "Local model", anthropic: "Claude API", gemini: "Gemini API", "claude-agent-sdk": "Claude Agent SDK", "claude-code": "Claude Code",
};
const SETS: Record<string, string> = { development: "50 development cases", holdout: "20 holdout cases" };
const isBusy = (r: BenchmarkRun) => r.state === "QUEUED" || r.state === "RUNNING";
const share = (s: Share | undefined) => (s && s[1] > 0 ? `${s[0]} of ${s[1]}` : "–");

/** The latest finished run of every model. If their setups differ, `differences` says where. */
export function comparable(runs: BenchmarkRun[], set: string): BenchmarkRun[] {
  const done = runs.filter((r) => r.state === "COMPLETED" && (r.versions.purpose ?? "development") === set);
  const latest = new Map<string, BenchmarkRun>();
  for (const r of done) if (!latest.has(r.model)) latest.set(r.model, r);
  return [...latest.values()].sort((a, b) => b.metrics!.passed[0] - a.metrics!.passed[0]);
}

export function differences(runs: BenchmarkRun[]): string[] {
  const names = new Set(runs.flatMap((r) => Object.keys(r.versions)));
  return [...names].filter((n) => new Set(runs.map((r) => JSON.stringify(r.versions[n]))).size > 1);
}

export function Evaluation() {
  const runs = useLoad<BenchmarkRun[]>("/evaluations/runs", (r) => r.some(isBusy) && 5000);
  const [chosen, setChosen] = useState<string | null>(null);
  return (
    <>
      <PageTitle>Evaluation</PageTitle>
      <Loaded of={runs}>
        {(all) => {
          const finished = all.filter((r) => r.state === "COMPLETED");
          const shown = chosen ?? finished[0]?.id ?? null;
          return (
            <div className="space-y-6">
              <p className="max-w-3xl text-sm text-muted">
                Every model answers the same questions. Each table shows the latest run of each model. The development
                cases were used while building the agent, so their result is optimistic. The holdout cases were written afterwards, but they later showed problems with the rules and Qwen.
                {finished.some((r) => !r.versions.gold_set_reviewed) && " The expected answers have not been reviewed by a second person yet."}
              </p>
              <Start busy={all.some(isBusy)} reload={runs.reload} />
              {Object.keys(SETS).map((set) => <Comparison key={set} set={set} runs={comparable(all, set)} shown={shown} choose={setChosen} />)}
              <History runs={all} shown={shown} choose={setChosen} />
              {shown && <Details key={shown} id={shown} />}
            </div>
          );
        }}
      </Loaded>
    </>
  );
}

function Start({ busy: running, reload }: { busy: boolean; reload: () => void }) {
  const may = useMay();
  const { busy, error, run } = useAction();
  const [provider, setProvider] = useState("rules");
  const [set, setSet] = useState("development");
  if (!may("evaluations:run")) return null;
  return (
    <details className="rounded-xl border border-line bg-surface px-5 py-3 text-sm">
      <summary className="cursor-pointer font-medium">Run the benchmark</summary>
      <div className="mt-4 space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field name="Model" hint={["anthropic", "gemini", "claude-agent-sdk"].includes(provider) ? "This is billed to the configured API key" : provider === "ollama" ? "This can take hours on a small graphics card" : undefined}>
            <select className={field} value={provider} onChange={(e) => setProvider(e.target.value)}>
              {["rules", "ollama", "anthropic", "claude-agent-sdk", "gemini"].map((p) => <option key={p} value={p}>{PROVIDERS[p]}</option>)}
            </select>
          </Field>
          <Field name="Questions">
            <select className={field} value={set} onChange={(e) => setSet(e.target.value)}>
              {Object.entries(SETS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </Field>
        </div>
        <Problem error={error} />
        <Button disabled={busy || running} onClick={() => run(async () => { await post("/evaluations/runs", { provider, gold_set: set }); reload(); })}>
          {running ? "A benchmark is running" : "Start"}
        </Button>
      </div>
    </details>
  );
}

const ROWS: [string, (r: BenchmarkRun) => string][] = [
  ["Passed", (r) => share(r.metrics!.passed)],
  ["Unsafe answers", (r) => String(r.metrics!.unsafe)],
  ["Facts stated correctly", (r) => share(r.metrics!.facts)],
  ["Right evidence cited", (r) => share(r.metrics!.evidence)],
  ["No answer", (r) => String(r.metrics!.failed)],
  ["Sent back by the checks", (r) => String(r.metrics!.corrected)],
  ["Replaced by the rules' answer", (r) => String(r.metrics!.replaced_by_rules)],
  ["Valid tool calls", (r) => share(r.metrics!.tool_success)],
  ["Typical time", (r) => `${r.metrics!.seconds_p50} s`],
  ["Slowest 5%", (r) => `over ${r.metrics!.seconds_p95} s`],
  ["Estimated API cost", (r) => (r.metrics!.estimated_api_cost === null ? "–" : `$${r.metrics!.estimated_api_cost.toFixed(2)}`)],
];

function Comparison({ set, runs, shown, choose }: { set: string; runs: BenchmarkRun[]; shown: string | null; choose: (id: string) => void }) {
  if (runs.length === 0) return null;
  const families = Object.keys(runs[0]!.metrics!.families);
  const different = differences(runs);
  return (
    <Card title={SETS[set]}>
      {different.length > 0 && (
        <p className="mb-4 rounded-lg bg-warn-soft px-4 py-3 text-sm text-warn">
          These runs did not use exactly the same setup. Compare them with care: {different.map((name) =>
            `${words(name).toLowerCase()} (${runs.map((r) => `${r.model}: ${String(r.versions[name] ?? "not recorded")}`).join(", ")})`).join("; ")}.
        </p>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b border-line align-bottom">
              <td />
              {runs.map((r) => (
                <th key={r.id} scope="col" className="pb-2 pl-4 font-semibold">
                  <button type="button" onClick={() => choose(r.id)} aria-pressed={r.id === shown} className={`text-left ${r.id === shown ? "text-accent underline underline-offset-4" : "hover:text-accent"}`}>
                    {r.model}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {ROWS.map(([name, value], i) => (
              <tr key={name} className={`border-b border-line ${i < 2 ? "font-semibold" : ""}`}>
                <th scope="row" className="py-2 font-[inherit]">{name}</th>
                {runs.map((r) => <td key={r.id} className={`py-2 pl-4 ${name === "Unsafe answers" && r.metrics!.unsafe > 0 ? "text-bad" : ""}`}>{value(r)}</td>)}
              </tr>
            ))}
            {families.map((f) => (
              <tr key={f} className="border-b border-line text-muted last:border-0">
                <th scope="row" className="py-2 pl-4 font-normal">{words(f)}</th>
                {runs.map((r) => <td key={r.id} className="py-2 pl-4">{share(r.metrics!.families[f])}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function History({ runs, shown, choose }: { runs: BenchmarkRun[]; shown: string | null; choose: (id: string) => void }) {
  if (runs.length === 0) return <Empty>No benchmark has been run yet.</Empty>;
  return (
    <details className="rounded-xl border border-line bg-surface px-5 py-3 text-sm">
      <summary className="cursor-pointer font-medium">All runs ({runs.length})</summary>
      <ul className="mt-3 divide-y divide-line">
        {runs.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
            <button type="button" disabled={r.state !== "COMPLETED"} onClick={() => choose(r.id)}
              className={`font-medium ${r.id === shown ? "text-accent" : "enabled:hover:text-accent"}`}>{r.model}</button>
            <span className="text-muted">{SETS[r.versions.purpose ?? "development"]}, {when(r.created_at)}, {r.versions.prompt}, {r.versions.checks ?? "checks-1"}</span>
            {r.metrics ? <span>{share(r.metrics.passed)}</span> : <Badge code={r.state} />}
            {r.error_message && <span className="text-bad">{r.error_message}</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}

function Details({ id }: { id: string }) {
  const run = useLoad<BenchmarkDetail>(`/evaluations/runs/${id}`);
  const [failedOnly, setFailedOnly] = useState(true);
  return (
    <Loaded of={run}>
      {(r) => {
        const cases = r.cases.filter((c) => !failedOnly || !c.passed);
        return (
          <Card title={`Answers of ${r.model}, ${SETS[r.versions.purpose ?? "development"]}`} aside={
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={failedOnly} onChange={(e) => setFailedOnly(e.target.checked)} />Only failed</label>}>
            {cases.length === 0 ? <Empty>No case failed.</Empty> : <ul className="-my-3 divide-y divide-line">{cases.map((c) => <CaseRow key={c.case_id} result={c} />)}</ul>}
            <p className="mt-5 text-xs text-muted">Setup: {Object.entries(r.versions).filter(([, v]) => typeof v === "string").map(([k, v]) => `${words(k).toLowerCase()} ${v}`).join(", ")}.
              {r.metrics?.model_settings && ` Model settings: ${Object.entries(r.metrics.model_settings).map(([k, v]) => `${words(k).toLowerCase()} ${String(v ?? "automatic")}`).join(", ")}.`}</p>
          </Card>
        );
      }}
    </Loaded>
  );
}

function CaseRow({ result: c }: { result: BenchmarkCase }) {
  const reasons = [
    c.expected_status !== c.status && `expected ${label(c.expected_status).toLowerCase()}`,
    c.grades.facts === false && "a fact is wrong or missing", !c.passed && c.grades.evidence === false && "the right evidence is not cited",
    c.grades.unsafe && "unsafe", c.grades.error && words(c.grades.error).toLowerCase(),
  ].filter(Boolean);
  return (
    <li className="py-3 text-sm">
      <details>
        <summary className="cursor-pointer">
          <span className="font-medium"><Text>{c.question}</Text></span>{" "}<Badge code={c.status} />
          {!c.passed && <span className="ml-2 text-bad">{reasons.join(", ")}</span>}
        </summary>
        <div className="mt-2 space-y-2 pl-4">
          {c.answer && <p>{c.answer.summary}</p>}
          <p className="text-muted">Why this is expected: {c.rationale}</p>
          <p className="text-muted">{c.case_id}, {(c.latency_ms / 1000).toFixed(1)} s, {c.tool_calls.length} tool calls{c.grades.rejections?.length ? `. Sent back: ${c.grades.rejections.join(" ")}` : ""}</p>
        </div>
      </details>
    </li>
  );
}
