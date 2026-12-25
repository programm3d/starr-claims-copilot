import { type FormEvent, useEffect, useState } from "react";
import { ApiError, api, type Me, whenSignedOut } from "./api";
import { AuditView } from "./AuditView";
import { ClaimView } from "./ClaimView";
import { useAction, usePath } from "./hooks";
import { MetricsView } from "./MetricsView";
import { Alert, Link } from "./parts";
import { QueueView } from "./QueueView";

type Session = "unknown" | "none" | "ended" | Me;

export function App() {
  const [session, setSession] = useState<Session>("unknown");
  const [problem, setProblem] = useState<string | null>(null);
  const path = usePath();
  const out = useAction();

  useEffect(() => {
    whenSignedOut(() => setSession((was) => (typeof was === "object" ? "ended" : "none")));
    api<Me>("GET", "/me")
      .then(setSession)
      .catch((error: ApiError) => {
        if (error.status !== 401) setProblem(error.message);
      });
  }, []);

  if (session === "unknown") {
    return <main className="center">{problem ? <Alert>{problem}</Alert> : <p>Loading…</p>}</main>;
  }
  if (typeof session === "string") {
    return <Login ended={session === "ended"} onDone={setSession} />;
  }
  const [, claim, audit] = /^\/claims\/([0-9a-f-]+)(\/audit)?$/.exec(path) ?? [];
  return (
    <div className="app">
      <header className="bar">
        <Link to="/">
          <strong>Starr Health</strong> Claims Copilot
        </Link>
        <nav>
          <Link to="/">Queue</Link>
          <Link to="/metrics">Metrics</Link>
        </nav>
        <span>{session.display_name}</span>
        <button
          type="button"
          disabled={out.busy}
          onClick={() =>
            out.run(async () => {
              await api("POST", "/auth/logout");
              setSession("none");
            })
          }
        >
          Sign out
        </button>
      </header>
      <Alert>{out.problem}</Alert>
      {claim && audit ? (
        <AuditView id={claim} key={claim} />
      ) : claim ? (
        <ClaimView id={claim} me={session} key={claim} />
      ) : path === "/metrics" ? (
        <MetricsView />
      ) : (
        <QueueView />
      )}
    </div>
  );
}

function Login({ ended, onDone }: { ended: boolean; onDone: (me: Me) => void }) {
  const { busy, problem, run } = useAction();
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => onDone(await api<Me>("POST", "/auth/login", Object.fromEntries(form))));
  };
  return (
    <main className="center">
      <form className="login" onSubmit={submit}>
        <h1>Starr Health Claims Copilot</h1>
        {ended && !problem && <p role="status">Your session has ended. Sign in to carry on.</p>}
        <label>
          User name
          <input name="username" autoComplete="username" required autoFocus />
        </label>
        <label>
          Password
          <input name="password" type="password" autoComplete="current-password" required />
        </label>
        <Alert>{problem}</Alert>
        <button type="submit" className="primary" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
