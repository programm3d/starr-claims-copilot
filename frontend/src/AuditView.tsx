import { useEffect } from "react";
import type { AuditEvent, AuditTrail } from "./api";
import { duration, money, time, words } from "./format";
import { useLoad } from "./hooks";
import { Icon } from "./icons";
import { Alert, DECISION, Link, Loading, stepName } from "./parts";

type Data = Record<string, unknown>;

const ACTION: Record<string, string> = {
  "claim.received": "Claim received",
  "claim.reprocessed": "Processing started again",
  "claim.extracted": "Documents read",
  "policy.looked_up": "Policy looked up",
  "claim.adjudicated": "Recommendation made",
  "claim.explained": "Explanation written",
  "claim.network_set": "Hospital network set",
  "claim.viewed": "Claim opened",
  "claim.taken": "Claim taken",
  "claim.released": "Claim put back",
  "claim.decided": "Decision made",
  "claim.failed": "Processing failed",
  "claim.duplicate_found_late": "Earlier claim with the same bill found after the decision",
  "core.submitted": "Sent to the core system",
  "core.confirmed": "Confirmed by the core system",
  "core.mismatch": "The core system holds something else",
  "core.replaced": "Not sent, a newer decision replaced it",
  "core.retry_requested": "Sending to the core system again",
};

function result(data: Data | null): string {
  if (!data || typeof data.decision !== "string") return "";
  const name = DECISION[data.decision as keyof typeof DECISION] ?? data.decision;
  return `${name}, ${money(String(data.payable))}`;
}

function title({ action, after }: AuditEvent): string {
  if (action.startsWith("step.")) {
    return `${stepName(String(after?.step))}: ${action === "step.failed" ? "failed" : "done"}`;
  }
  return ACTION[action] ?? words(action.replaceAll(".", " "));
}

function details({ action, before, after }: AuditEvent): string[] {
  const data = after ?? {};
  if (action.startsWith("step."))
    return [
      typeof data.duration_ms === "number" ? duration(data.duration_ms) : "",
      Number(data.attempt) > 1 ? `attempt ${data.attempt}` : "",
      typeof data.error === "string" ? data.error : "",
    ];
  switch (action) {
    case "claim.decided": {
      const lines = data.line_changes as { label: string; before: string; after: string }[];
      return [
        data.action === "approve" ? "Accepted" : `Changed from ${result(before)}`,
        result(after),
        ...lines.map((x) => `${x.label}: ${money(x.before)} to ${money(x.after)}`),
        data.reason ? `Reason: ${data.reason}` : "",
        data.sent_to_core ? "" : "not sent to the core",
      ];
    }
    case "claim.adjudicated":
      return [
        result(after),
        data.claim_type === "daycare" ? "Day care" : "",
        ...((data.fraud_flags as string[]) ?? []).map((flag) => `flag: ${words(flag).toLowerCase()}`),
      ];
    case "claim.extracted":
      return [`${data.fields} values`, `${data.lines} bill lines`, `cost ₹${data.cost_inr}`];
    case "claim.explained": {
      const dropped = (data.dropped as string[]) ?? [];
      return [
        `${(data.clauses as string[]).length} clauses`,
        dropped.length ? `left out: ${dropped.join("; ")}` : "",
        `cost ₹${data.cost_inr}`,
      ];
    }
    case "policy.looked_up":
      return [String(data.plan ?? "plan not known"), `source: ${words(String(data.source))}`];
    case "claim.network_set":
      return [data.network ? "In the network" : "Not in the network", String(data.hospital ?? "")];
    case "core.submitted":
      return [result(after), `reference ${data.reference_number}`];
    case "core.confirmed":
    case "core.mismatch":
      return [`reference ${data.reference_number}`, money(String(data.payable))];
    case "claim.received":
    case "claim.reprocessed":
      return [`run ${data.run}`, `${data.files} files`];
    case "claim.failed":
      return [String(data.why)];
    default:
      return [];
  }
}

export function AuditView({ id }: { id: string }) {
  const { data, error } = useLoad<AuditTrail>(`/claims/${id}/audit`, () => 30);
  useEffect(() => {
    document.title = data ? `Audit of ${data.claim_id}` : "Audit";
  }, [data]);
  return (
    <main className="queue">
      <p className="back">
        <Link to={`/claims/${id}`}>
          <Icon name="back" />
          Claim
        </Link>
      </p>
      <div className="toolbar">
        <h1>Audit trail{data && ` of ${data.claim_id}`}</h1>
        <a className="button" href={`/api/claims/${id}/audit?download=true`}>
          <Icon name="download" />
          Download as JSON
        </a>
      </div>
      <Alert>{error}</Alert>
      {!data && !error && <Loading rows={10} />}
      {data && (
        <div className="scroll">
          <table className="trail">
            <thead>
              <tr>
                <th>Time</th>
                <th>Who</th>
                <th>What</th>
                <th>Versions</th>
              </tr>
            </thead>
            <tbody>
              {data.events.map((event) => (
                <tr key={event.id} data-by={event.actor === "system" ? "system" : "person"}>
                  <td className="nowrap">{time(event.at)}</td>
                  <td>{event.actor === "system" ? "System" : event.actor}</td>
                  <td>
                    <strong>{title(event)}</strong>
                    <div className="note">{details(event).filter(Boolean).join(" · ")}</div>
                  </td>
                  <td className="note">
                    {[
                      event.ruleset_version && `rules ${event.ruleset_version}`,
                      event.model_id,
                      event.prompt_version && `prompt ${event.prompt_version}`,
                    ]
                      .filter(Boolean)
                      .join(", ")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
