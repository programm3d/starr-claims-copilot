import { type ReactNode, useEffect, useState } from "react";
import type { Metrics, Override } from "./api";
import { duration, money, time } from "./format";
import { useLoad } from "./hooks";
import { Icon } from "./icons";
import { Alert, DECISION, DecisionTag, Link, Loading, stepName } from "./parts";

const BASELINE_DAYS = 4;
const NONE = "–";
const seconds = (value: number | null) => (value === null ? NONE : duration(value * 1000));

export function MetricsView() {
  const [tests, setTests] = useState(false);
  const { data, error } = useLoad<Metrics>(`/metrics?include_eval=${tests}`, () => 30);
  const list = useLoad<{ overrides: Override[] }>("/overrides", () => 30);
  useEffect(() => {
    document.title = "Metrics";
  }, []);
  const slowest = Math.max(1, ...(data?.steps ?? []).map((step) => step.median_ms ?? 0));
  const overrides = (list.data?.overrides ?? []).filter((row) => tests || row.source === "upload");

  return (
    <main className="queue figures">
      <p className="back">
        <Link to="/">
          <Icon name="back" />
          Queue
        </Link>
      </p>
      <div className="toolbar">
        <h1>Metrics</h1>
        <label className="check">
          <input
            type="checkbox"
            checked={tests}
            onChange={(event) => setTests(event.target.checked)}
          />{" "}
          Include test claims
        </label>
      </div>
      <Alert>{error ?? list.error}</Alert>
      {!data && !error && <Loading />}
      {data && (
        <>
          {data.received === 0 && (
            <p className="notice">
              No {tests ? "" : "real "}claims yet.
              {!tests && " Test claims are left out: tick the box to see them."}
            </p>
          )}
          <dl className="totals">
            <Figure name="Received to decided, median" big>
              {seconds(data.turnaround_seconds.median)}
            </Figure>
            <Figure name="90% decided within">{seconds(data.turnaround_seconds.p90)}</Figure>
            <Figure name="Before the copilot">{BASELINE_DAYS} days</Figure>
            <Figure name="Received to ready, median">{seconds(data.ready_seconds.median)}</Figure>
            <Figure name="Claims decided">
              {data.decided} of {data.received}
            </Figure>
            <Figure name="Accepted without change">
              {data.accepted_share === null ? NONE : `${Math.round(data.accepted_share * 100)}%`}
            </Figure>
            <Figure name="Processing cost per claim">
              {data.cost_inr_per_claim === null ? NONE : money(data.cost_inr_per_claim)}
            </Figure>
            <Figure name="Jobs waiting">
              {data.waiting_jobs}
              {data.oldest_waiting_seconds >= 1 &&
                `, the oldest for ${seconds(data.oldest_waiting_seconds)}`}
            </Figure>
          </dl>

          <h2>Fraud flags on decided claims</h2>
          <p>
            {data.flags.rejected} rejected, {data.flags.query} sent back with a query,{" "}
            {data.flags.paid} paid anyway.
          </p>

          <h2>Time for each step</h2>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Step</th>
                  <th className="number">Runs</th>
                  <th className="number">Failed</th>
                  <th className="number">Median</th>
                  <th className="number">90% within</th>
                </tr>
              </thead>
              <tbody>
                {data.steps.map((step) => (
                  <tr key={step.step}>
                    <td>{stepName(step.step)}</td>
                    <td className="number">{step.count}</td>
                    <td className="number">{step.failed}</td>
                    <td className="number meter">
                      <i
                        aria-hidden="true"
                        style={{ transform: `scaleX(${(step.median_ms ?? 0) / slowest})` }}
                      />
                      {step.median_ms === null ? NONE : duration(step.median_ms)}
                    </td>
                    <td className="number">{step.p90_ms === null ? NONE : duration(step.p90_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <h2>Overrides</h2>
          {data.overrides.length > 0 && (
            <p>
              {data.overrides
                .map((o) =>
                  o.from === o.to
                    ? `${DECISION[o.from]} with another amount: ${o.count}`
                    : `${DECISION[o.from]} to ${DECISION[o.to]}: ${o.count}`,
                )
                .join(" · ")}
            </p>
          )}
          {overrides.length === 0 ? (
            <p className="note">No officer has changed a recommendation.</p>
          ) : (
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Claim</th>
                    <th>When</th>
                    <th>Officer</th>
                    <th>Recommended</th>
                    <th>Decided</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {overrides.map((row) => (
                    <tr key={row.id + row.at}>
                      <td>
                        <Link to={`/claims/${row.id}`}>{row.claim_id}</Link>
                      </td>
                      <td className="nowrap">{time(row.at)}</td>
                      <td>{row.officer}</td>
                      <td>
                        <DecisionTag decision={row.recommended.decision} />{" "}
                        {money(row.recommended.payable)}
                      </td>
                      <td>
                        <DecisionTag decision={row.final.decision} /> {money(row.final.payable)}
                        {row.lines_changed > 0 && (
                          <span className="note"> bill lines changed: {row.lines_changed}</span>
                        )}
                      </td>
                      <td>{row.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </main>
  );
}

function Figure(props: { name: string; big?: boolean; children: ReactNode }) {
  return (
    <div className={props.big ? "lead" : undefined}>
      <dt>{props.name}</dt>
      <dd className={props.big ? "big" : undefined}>{props.children}</dd>
    </div>
  );
}
