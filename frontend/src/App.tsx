import { useEffect, useState } from "react";

type Readiness = {
  status: "ok" | "degraded";
  checks: Record<string, "ok" | "fail">;
};

type State =
  | { kind: "loading" }
  | { kind: "ready"; data: Readiness }
  | { kind: "error"; message: string };

const GAMES = [
  "Tsabo Sivy",
  "Poker",
  "Rami",
  "Échecs",
  "Ludo",
  "Domino",
  "Course Gravité",
  "Loto 90",
];

// Step 1 placeholder: proves the nginx -> api -> postgres/redis chain works.
export function App() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    const ctrl = new AbortController();
    fetch("/api/health/ready", { signal: ctrl.signal })
      .then(async (r) => setState({ kind: "ready", data: (await r.json()) as Readiness }))
      .catch((e: unknown) => {
        if (!ctrl.signal.aborted) setState({ kind: "error", message: String(e) });
      });
    return () => ctrl.abort();
  }, []);

  return (
    <main className="shell">
      <h1>PvP Ariary</h1>
      <p className="muted">Socle technique — étape 1</p>

      <section className="card">
        <h2>État du serveur</h2>
        {state.kind === "loading" && <p className="muted">Vérification…</p>}
        {state.kind === "error" && <p className="fail">API injoignable : {state.message}</p>}
        {state.kind === "ready" && (
          <ul className="checks">
            {Object.entries(state.data.checks).map(([name, value]) => (
              <li key={name}>
                <span>{name}</span>
                <span className={value === "ok" ? "ok" : "fail"}>{value}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="card">
        <h2>Jeux prévus</h2>
        <ul className="games">
          {GAMES.map((g) => (
            <li key={g}>{g}</li>
          ))}
        </ul>
      </section>
    </main>
  );
}
