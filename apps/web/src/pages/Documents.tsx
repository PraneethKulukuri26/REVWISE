import { type FormEvent, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useMay } from "../App";
import { type DocumentSummary, upload } from "../api";
import { Badge, Button, Card, Empty, Field, Loaded, PageTitle, Problem, day, field, useAction, useLoad, words } from "../ui";

export const TYPES = ["ENGINEERING_CHANGE_NOTICE", "SERVICE_MANUAL", "PARTS_CATALOG", "BOM_EXPORT", "PART_MASTER", "MACHINE_REGISTER"];

export function Documents() {
  const may = useMay();
  const [filter, setFilter] = useSearchParams();
  const type = filter.get("type") ?? "";
  const list = useLoad<{ items: DocumentSummary[]; total: number }>(
    `/documents?limit=100${type && `&type=${type}`}`,
    (d) => d.items.some((i) => i.state === "RECEIVED") && 1500,
  );
  return (
    <>
      <PageTitle>Documents</PageTitle>
      <div className="space-y-6">
        {may("documents:write") && <Upload />}
        <Card title="Library" aside={
          <label className="flex items-center gap-2 text-sm text-muted">Show
            <select className={field} value={type} onChange={(e) => setFilter(e.target.value ? { type: e.target.value } : {})}>
              <option value="">All types</option>
              {TYPES.map((t) => <option key={t} value={t}>{words(t)}</option>)}
            </select>
          </label>}>
          <Loaded of={list}>
            {({ items }) => items.length === 0 ? <Empty>No documents here yet.</Empty> : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead><tr className="border-b border-line text-muted">
                    {["Document", "Type", "Issued", "Status", "Reading"].map((h) => <th key={h} className="pb-2 pr-4 font-medium">{h}</th>)}
                  </tr></thead>
                  <tbody>
                    {items.map((d) => (
                      <tr key={d.id} className="border-b border-line last:border-0">
                        <td className="py-2.5 pr-4"><Link to={`/documents/${d.id}`} className="font-medium hover:text-accent">{d.title ?? d.filename}{d.version_label && `, ${d.version_label}`}</Link></td>
                        <td className="py-2.5 pr-4 text-muted">{d.type ? words(d.type) : "–"}</td>
                        <td className="py-2.5 pr-4 whitespace-nowrap text-muted">{day(d.issued_at)}</td>
                        <td className="py-2.5 pr-4">{d.status ? <Badge code={d.status} /> : "–"}</td>
                        <td className="py-2.5"><Badge code={d.state} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Loaded>
        </Card>
      </div>
    </>
  );
}

function Upload() {
  const go = useNavigate();
  const form = useRef<HTMLFormElement>(null);
  const [name, setName] = useState("");
  const { busy, error, run } = useAction();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    run(async () => {
      const data = new FormData(form.current!);
      for (const [key, value] of [...data.entries()]) if (value === "") data.delete(key);
      go(`/documents/${(await upload(data)).id}`);
    });
  };
  return (
    <Card title="Add a document">
      <form ref={form} onSubmit={submit} className="space-y-4">
        <Field name="File" hint="PDF, CSV or XLSX. Uploading does not change any answer until the document is published.">
          <input className={field} type="file" name="file" accept=".pdf,.csv,.xlsx" required onChange={(e) => setName(e.target.files?.[0]?.name ?? "")} />
        </Field>
        <Details csv={name.toLowerCase().endsWith(".csv")} />
        <Problem error={error} />
        <Button type="submit" disabled={busy || !name}>{busy ? "Uploading…" : "Upload"}</Button>
      </form>
    </Card>
  );
}

export function Details({ csv }: { csv?: boolean }) {
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      <Field name="Issue date" hint={csv ? "CSV files do not state one, so give it here" : "Only if the file does not say"}>
        <input className={field} type="date" name="issued_at" />
      </Field>
      <Field name="Version" hint="Only if the file does not say"><input className={field} name="version_label" maxLength={200} /></Field>
      <Field name="Type">
        <select className={field} name="document_type" defaultValue=""><option value="">Recognise it</option>
          {TYPES.map((t) => <option key={t} value={t}>{words(t)}</option>)}</select>
      </Field>
    </div>
  );
}
