import type { MouseEvent, ReactNode } from "react";
import type { ClaimType, Decision, QueueRow } from "./api";
import { words } from "./format";
import { navigate } from "./hooks";
import { Icon } from "./icons";

export const DECISION: Record<Decision, string> = {
  approve: "Approve",
  partial: "Pay in part",
  reject: "Reject",
  query: "Query",
};

export function DecisionTag({ decision }: { decision: Decision }) {
  return (
    <span className="tag" data-kind={decision}>
      {DECISION[decision]}
    </span>
  );
}

export const CLAIM_TYPE: Record<ClaimType, string> = { inpatient: "Inpatient", daycare: "Day care" };

export function FlagTags({ flags }: { flags: string[] }) {
  return flags.map((flag) => (
    <span className="tag" data-kind="flag" key={flag}>
      <Icon name="flag" />
      {words(flag)}
    </span>
  ));
}

export const STEPS: [name: string, label: string][] = [
  ["download", "Fetch files"],
  ["classify", "Sort pages"],
  ["extract", "Read values"],
  ["policy_lookup", "Look up policy"],
  ["decide", "Work out amount"],
];

export const stepName = (id: string) =>
  ({
    "core.submit": "Send to core",
    recheck: "Check again for a duplicate",
    explain: "Explain in plain words",
  })[id] ??
  STEPS.find(([name]) => name === id)?.[1] ??
  id;

export function progress(row: Pick<QueueRow, "status" | "step">): string {
  if (row.status === "processing") {
    const at = STEPS.findIndex(([name]) => name === row.step);
    return at < 0 ? "Processing" : `${STEPS[at]?.[1]} (${at + 1}/${STEPS.length})`;
  }
  return { queued: "Waiting to start", ready: "Ready", failed: "Failed", decided: "Decided" }[
    row.status
  ];
}

export function Link(props: { to: string; current?: boolean; children: ReactNode }) {
  const { to, current, children } = props;
  const go = (event: MouseEvent) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.button) return;
    event.preventDefault();
    navigate(to);
  };
  return (
    <a href={to} onClick={go} aria-current={current ? "page" : undefined}>
      {children}
    </a>
  );
}

/** Grey bars where the content will be, so the page does not jump when it comes. */
export function Loading({ rows = 6 }: { rows?: number }) {
  return (
    <div className="loading" role="status">
      <span>Loading…</span>
      {Array.from({ length: rows }, (_, index) => (
        <i key={index} />
      ))}
    </div>
  );
}

export function Alert({ children }: { children: ReactNode }) {
  return children ? (
    <p className="alert" role="alert">
      {children}
    </p>
  ) : null;
}
