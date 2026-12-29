import { type FormEvent, createContext, useContext, useEffect, useState } from "react";
import { Link, NavLink, Navigate, Route, Routes } from "react-router-dom";
import { type Me, get, token, whenSignedOut } from "./api";
import { Discrepancies } from "./pages/Discrepancies";
import { DocumentPage } from "./pages/DocumentPage";
import { Documents } from "./pages/Documents";
import { Evaluation } from "./pages/Evaluation";
import { Home } from "./pages/Home";
import { InvestigationPage } from "./pages/InvestigationPage";
import { Reviews } from "./pages/Reviews";
import { EvidenceProvider } from "./pages/EvidenceViewer";
import { Button, Field, Problem, field, useAction, words } from "./ui";

/** The licence asks for this link. Whoever runs a changed version puts the address of their own source here. */
const SOURCE = "https://github.com/PraneethKulukuri26/REVWISE";
const Signed = createContext<Me | null>(null);
export const useMe = () => useContext(Signed);
/** The server enforces permissions. The interface only uses them to leave out what would be refused. */
export const useMay = () => {
  const me = useContext(Signed);
  return (permission: string) => me?.permissions.includes(permission) ?? false;
};

export function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [checking, setChecking] = useState(Boolean(token.get()));
  useEffect(() => {
    whenSignedOut(() => setMe(null));
    if (token.get()) get<Me>("/me").then(setMe).catch(() => {}).finally(() => setChecking(false));
  }, []);
  if (checking) return <p role="status" className="p-10 text-muted">Loading…</p>;
  if (!me) return <SignIn onSignedIn={setMe} />;
  return (
    <Signed value={me}>
      <EvidenceProvider>
        <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:p-3">Skip to content</a>
        <header className="border-b border-line bg-surface">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3 sm:px-6">
            <Link to="/" className="text-lg font-bold tracking-tight text-accent">REVWISE</Link>
            <nav aria-label="Main" className="flex flex-wrap gap-1 text-sm font-medium">
              {[["/", "Ask"], ["/documents", "Documents"], ["/disagreements", "Disagreements"], ["/reviews", "Reviews"], ["/evaluation", "Evaluation"]].map(
                ([to, name]) => (
                  <NavLink key={to} to={to!} end={to === "/"}
                    className={({ isActive }) =>
                      `rounded-lg px-3 py-1.5 ${isActive ? "bg-accent-soft text-accent" : "text-muted hover:text-ink"}`}>
                    {name}
                  </NavLink>
                ))}
            </nav>
            <div className="ml-auto flex items-center gap-3 text-sm text-muted">
              <span>{me.tenant} · {words(me.role)}</span>
              <button type="button" className="underline underline-offset-2 hover:text-ink"
                onClick={() => { token.clear(); setMe(null); }}>Sign out</button>
            </div>
          </div>
        </header>
        <main id="main" className="mx-auto max-w-6xl px-4 py-8 sm:px-6">
          <Routes>
            <Route path="/" element={<Home />} />
            <Route path="/investigations/:id" element={<InvestigationPage />} />
            <Route path="/documents" element={<Documents />} />
            <Route path="/documents/:id" element={<DocumentPage />} />
            <Route path="/disagreements" element={<Discrepancies />} />
            <Route path="/reviews" element={<Reviews />} />
            <Route path="/evaluation" element={<Evaluation />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
        <footer className="mx-auto max-w-6xl px-4 pb-8 text-xs text-muted sm:px-6">
          Demonstration with fictional companies, parts and documents. Not a source of repair instructions.{" "}
          <a href={SOURCE} target="_blank" rel="noreferrer" className="underline underline-offset-2">Source code (AGPL-3.0)</a>
        </footer>
      </EvidenceProvider>
    </Signed>
  );
}

function SignIn({ onSignedIn }: { onSignedIn: (me: Me) => void }) {
  const [value, setValue] = useState("");
  const { busy, error, run } = useAction();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    run(async () => { token.set(value.trim()); onSignedIn(await get<Me>("/me")); });
  };
  return (
    <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center px-6">
      <h1 className="text-3xl font-bold tracking-tight text-accent">REVWISE</h1>
      <p className="mt-2 text-muted">Find out whether an engineering change affects a part, a machine or a procedure, and see the source.</p>
      <form onSubmit={submit} className="mt-8 space-y-4">
        <Field name="Access token" hint="Create one with packages.domain.create_token. It is kept only in this browser tab.">
          <input className={field} type="password" autoComplete="off" autoFocus required value={value}
            onChange={(e) => setValue(e.target.value)} />
        </Field>
        <Problem error={error} />
        <Button type="submit" disabled={busy || !value.trim()}>{busy ? "Signing in…" : "Sign in"}</Button>
      </form>
    </main>
  );
}
