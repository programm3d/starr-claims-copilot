import { useEffect, useState } from "react";

type Status = "checking" | "ready" | "unavailable";

const LABEL: Record<Status, string> = {
  checking: "Checking service…",
  ready: "Service ready",
  unavailable: "Service unavailable. Try again in a minute.",
};

export function App() {
  const [status, setStatus] = useState<Status>("checking");

  useEffect(() => {
    const controller = new AbortController();
    fetch("/readyz", { signal: controller.signal })
      .then((response) => setStatus(response.ok ? "ready" : "unavailable"))
      .catch(() => {
        if (!controller.signal.aborted) setStatus("unavailable");
      });
    return () => controller.abort();
  }, []);

  return (
    <main>
      <h1>Starr Health Claims Copilot</h1>
      <p role="status" data-status={status}>
        {LABEL[status]}
      </p>
    </main>
  );
}
