/** Everything the server sends. Amounts arrive as text and are only ever formatted here. */

export type Decision = "approve" | "partial" | "reject" | "query";
export type ClaimStatus = "queued" | "processing" | "ready" | "failed" | "decided";
export type ClaimType = "inpatient" | "daycare";
export type Confidence = "high" | "medium" | "low";
export type Box = [left: number, top: number, right: number, bottom: number];

export interface Me {
  username: string;
  display_name: string;
  role: "officer" | "admin";
}

export interface Totals {
  claim_type: ClaimType;
  decision: Decision;
  billed: string;
  payable: string;
  flags: string[];
}

export interface ClaimSummary {
  id: string;
  claim_id: string;
  policy_number: string;
  source: "upload" | "eval" | "seed";
  status: ClaimStatus;
  received_at: string;
  assigned_to: string | null;
}

export interface QueueRow extends ClaimSummary {
  patient: string | null;
  plan: string | null;
  step: string | null;
  recommendation: Totals | null;
  core: string | null;
  /** What the officer decided, once the claim is decided. */
  final: Outcome | null;
}

export interface Outcome {
  action: "approve" | "override";
  decision: Decision;
  payable: string;
}

export interface OfficerDecision extends Outcome {
  reason: string | null;
  line_changes: { line: number; label: string; billed: string; before: string; after: string }[];
  officer: string;
  at: string;
  run: number;
  can_change: boolean;
}

export interface AuditEvent {
  id: number;
  at: string;
  actor: string;
  action: string;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  ruleset_version: string | null;
  model_id: string | null;
  prompt_version: string | null;
}

export interface AuditTrail {
  claim_id: string;
  events: AuditEvent[];
}

interface Spread {
  median: number | null;
  p90: number | null;
}

export interface Metrics {
  received: number;
  decided: number;
  turnaround_seconds: Spread;
  ready_seconds: Spread;
  accepted_share: number | null;
  overrides: { from: Decision; to: Decision; count: number }[];
  flags: { paid: number; rejected: number; query: number };
  steps: {
    step: string;
    count: number;
    failed: number;
    median_ms: number | null;
    p90_ms: number | null;
  }[];
  waiting_jobs: number;
  oldest_waiting_seconds: number;
  cost_inr_per_claim: string | null;
}

export interface Override {
  id: string;
  claim_id: string;
  source: ClaimSummary["source"];
  at: string;
  officer: string;
  recommended: Pick<Outcome, "decision" | "payable">;
  final: Pick<Outcome, "decision" | "payable">;
  lines_changed: number;
  reason: string;
}

export interface Queue {
  total: number;
  page: number;
  page_size: number;
  claims: QueueRow[];
}

/** Where on the scans something was read. */
export interface Place {
  page_id: string | null;
  box: Box | null;
}

export interface Field extends Place {
  name: string;
  value: string | null;
  text: string | null;
  confidence: Confidence;
  method: string;
  chosen: boolean;
}

export interface Line extends Place {
  label: string;
  billed: string;
  payable: string;
  clauses: string[];
  reason: string;
  category: string | null;
  confidence: Confidence | null;
}

export interface Step {
  label: string;
  change: string;
  total: string;
  clauses: string[];
  reason: string;
}

export interface Explanation {
  summary: string | null;
  clauses: Record<string, { meaning: string; quote: string }>;
}

export interface Finding {
  code: string;
  severity: "flag" | "issue" | "info";
  message: string;
  other_claim: { claim_id: string; id: string } | null;
}

export interface PageInfo {
  id: string;
  file: string;
  page_no: number;
  type: string | null;
  width: number;
  height: number;
  /** Counter-clockwise quarter turns that make the page upright. */
  quarter_turns: number;
}

export interface Policy {
  source: "core" | "old_copy" | "id_card";
  plan: string | null;
  member_name: string | null;
  age: number | null;
  sum_insured: string | null;
  first_start: string | null;
}

export interface Case extends ClaimSummary {
  mine: boolean;
  version: number;
  sends_to_core: boolean;
  network: boolean | null;
  /** Who said it: it came with the claim, is known of the hospital, or an officer set it. */
  network_source: "request" | "hospital" | "officer" | null;
  can_set_network: boolean;
  run: { number: number; status: string; step: string | null; error: string | null };
  policy: Policy | null;
  pages: PageInfo[];
  fields: Field[];
  findings: Finding[];
  recommendation:
    | (Totals & {
        ruleset_version: string;
        /** Null for recommendations made before reasons were kept. */
        reason: string | null;
        clauses: Record<string, string>;
        /** Written by the LLM a little after the claim is ready, and checked. Often missing. */
        explanation: Explanation | null;
        lines: Line[];
        steps: Step[];
      })
    | null;
  decision: OfficerDecision | null;
  core: {
    state: string;
    error: string | null;
    reference_number: string | null;
    can_retry: boolean;
  } | null;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

/** Told when the server no longer knows who we are. */
let onSignedOut = () => {};
export function whenSignedOut(callback: () => void) {
  onSignedOut = callback;
}

export async function api<T>(method: string, path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { "Content-Type": "application/json" };
  }
  let response: Response;
  try {
    response = await fetch(`/api${path}`, init);
  } catch {
    throw new ApiError(0, "The server cannot be reached. Check your connection.");
  }
  if (response.status === 401 && path !== "/auth/login") onSignedOut();
  if (!response.ok) {
    const answer = await response.json().catch(() => null);
    const message = answer?.error?.message ?? "Something went wrong. Try again in a minute.";
    throw new ApiError(response.status, message);
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}
