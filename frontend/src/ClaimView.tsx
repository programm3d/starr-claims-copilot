import { type ReactNode, useEffect, useMemo, useState } from "react";
import {
  api,
  type Case,
  type Explanation,
  type Field,
  type Finding,
  type Line,
  type Me,
  type OfficerDecision,
  type Place,
} from "./api";
import { Decide, type Mode } from "./Decide";
import { age, date, fieldValue, money, pageType, time, words } from "./format";
import { navigate, useAction, useKeys, useLoad } from "./hooks";
import { Icon } from "./icons";
import { PageViewer } from "./PageViewer";
import { Alert, CLAIM_TYPE, DecisionTag, FlagTags, Link, Loading, progress, STEPS } from "./parts";
import { openNextClaim } from "./QueueView";

const LABELS: Record<string, string> = {
  patient_name: "Patient",
  admission_date: "Admitted",
  discharge_date: "Discharged",
  diagnosis: "Diagnosis",
  total_billed: "Total billed",
  printed_total: "Printed total",
  bill_no: "Bill number",
  bill_date: "Bill date",
  room: "Room",
  procedure: "Procedure",
  history: "History",
  age: "Age",
  birth_date: "Birth date",
  policy_number: "Policy number",
  plan: "Plan on card",
  sum_insured: "Sum insured on card",
  collected: "Lab sample date",
  hospital: "Hospital",
  day_care: "Day care",
};
const NEEDED = ["patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed"];

/** The fields that show what a finding is about. */
const SHOWN_BY: Record<string, string[]> = {
  duplicate_bill: ["bill_no"],
  total_mismatch: ["printed_total"],
  low_confidence_total: ["printed_total"],
  impossible_dates: ["admission_date", "discharge_date"],
  low_confidence_dates: ["admission_date", "discharge_date"],
  dates_disagree: ["admission_date", "discharge_date"],
  admission_date_unclear: ["admission_date"],
  discharge_date_unclear: ["discharge_date"],
  short_stay: ["admission_date", "discharge_date"],
  name_age_mismatch: ["patient_name", "age", "birth_date"],
  low_confidence_name: ["patient_name"],
  patient_name_unclear: ["patient_name"],
  low_confidence_age: ["age", "birth_date"],
  policy_number_differs: ["policy_number"],
  diagnosis_unclear: ["diagnosis"],
  diagnosis_unknown: ["diagnosis"],
  possible_exclusion: ["diagnosis", "history"],
  low_confidence_room: ["room"],
  room_type_unknown: ["room"],
  room_rate_unknown: ["room"],
  bill_before_admission: ["bill_date", "admission_date"],
  lab_outside_stay: ["collected", "admission_date", "discharge_date"],
  eyes_unknown: ["procedure", "diagnosis"],
  network_unknown: ["hospital"],
  day_care_long_stay: ["day_care", "admission_date", "discharge_date"],
};

interface Reading {
  value: string;
  places: Field[];
}

interface Group {
  name: string;
  main: Field | null;
  others: Reading[];
}

const isMain = (group: Group) => NEEDED.includes(group.name);

/** One row for each field. Other readings appear only when they say something else. */
function grouped(fields: Field[]): Group[] {
  return Object.keys(LABELS).flatMap((name) => {
    const readings = fields.filter((field) => field.name === name);
    if (!readings.length) return NEEDED.includes(name) ? [{ name, main: null, others: [] }] : [];
    const main = readings.find((field) => field.chosen) ?? null;
    const others = new Map<string, Reading>();
    for (const field of readings) {
      const value = fieldValue(field);
      if (main && value === fieldValue(main)) continue;
      const same = others.get(value) ?? { value, places: [] };
      same.places.push(field);
      others.set(value, same);
    }
    return [{ name, main, others: [...others.values()] }];
  });
}

export function ClaimView({ id, me }: { id: string; me: Me }) {
  const { data, error, reload } = useLoad<Case>(`/claims/${id}`, (found) =>
    found && (found.status === "queued" || found.status === "processing") ? 2 : 30,
  );
  const [shown, setShown] = useState<Place | null>(null);
  const [deciding, setDeciding] = useState<Mode | null>(null);
  const action = useAction();
  const groups = useMemo(() => grouped(data?.fields ?? []), [data]);
  const made = data?.recommendation ?? null;

  // In the order they appear on the screen, for J and K.
  const readings = (some: Group[]) =>
    some.flatMap((g) => [g.main, ...g.others.flatMap((other) => other.places)]);
  const stops: Place[] = [
    ...readings(groups.filter(isMain)),
    ...(made?.lines ?? []),
    ...readings(groups.filter((group) => !isMain(group))),
  ].filter((place): place is Field | Line => Boolean(place?.page_id));
  const at = stops.findIndex((place) => samePlace(place, shown));
  const show = (place: Place) => setShown({ page_id: place.page_id, box: place.box });
  const move = (by: number) => {
    const to = stops[at < 0 ? (by > 0 ? 0 : stops.length - 1) : at + by];
    if (to) show(to);
  };
  const next = () => action.run(() => openNextClaim(action.setProblem));
  const mayDecide =
    data?.status === "ready" && made !== null && (data.mine || !data.assigned_to);
  const mayChange = data?.status === "decided" && made !== null && data.decision?.can_change;
  useKeys({
    j: () => move(1),
    k: () => move(-1),
    n: next,
    a: () => mayDecide && setDeciding("accept"),
    o: () => (mayDecide || mayChange) && setDeciding("override"),
  });

  useEffect(() => {
    document.title = data ? `Claim ${data.claim_id}` : "Claim";
  }, [data]);
  useEffect(() => {
    document.querySelector(".case [aria-current=true]")?.scrollIntoView({ block: "nearest" });
  }, [shown]);

  if (!data)
    return <main className="center">{error ? <Alert>{error}</Alert> : <Loading />}</main>;

  const change = (method: string, path: string, body?: unknown) =>
    action.run(async () => {
      try {
        await api(method, `/claims/${id}/${path}`, body);
      } finally {
        await reload();
      }
    });
  const open = data.status !== "decided";
  const working = data.status === "queued" || data.status === "processing";
  const pages = new Map(data.pages.map((page) => [page.id, page]));
  const source = (place: Place) => pageType(pages.get(place.page_id ?? "")?.type ?? null);
  const place = { shown, show, source };

  return (
    <main className="claim">
      <PageViewer pages={data.pages} shown={shown} onPage={setShown} />
      <section className="case" aria-label="Case">
        <header>
          <p className="back">
            <Link to="/">
              <Icon name="back" />
              Queue
            </Link>
          </p>
          <div className="toolbar">
            <h1>{data.claim_id}</h1>
            {open && !data.assigned_to && (
              <button type="button" disabled={action.busy} onClick={() => change("POST", "claim")}>
                Take this claim
              </button>
            )}
            {open && data.assigned_to && (data.mine || me.role === "admin") && (
              <button
                type="button"
                disabled={action.busy}
                onClick={() => change("DELETE", "claim")}
              >
                Put back
              </button>
            )}
            {open && !working && (data.mine || !data.assigned_to) && (
              <button
                type="button"
                disabled={action.busy}
                onClick={() => change("POST", "reprocess")}
              >
                Process again
              </button>
            )}
            <button type="button" disabled={action.busy} onClick={next}>
              Next claim <kbd>N</kbd>
            </button>
          </div>
          <p className="note">
            Policy {data.policy_number} · received {time(data.received_at)} ({age(data.received_at)}{" "}
            ago) · {data.source}
            {" · "}
            <Link to={`/claims/${id}/audit`}>Audit trail</Link>
          </p>
          <Alert>{action.problem ?? error}</Alert>
          {open && data.assigned_to && (
            <p className={data.mine ? "note" : "notice"}>
              {data.mine
                ? "You have this claim."
                : `${data.assigned_to} has this claim. You can read it.`}
            </p>
          )}
        </header>

        {working && <Progress claim={data} />}
        {data.status === "failed" && (
          <Alert>
            {data.run.error ?? "The claim could not be processed."} Use “Process again”, or ask for
            the files again.
          </Alert>
        )}
        {made && !working && (
          <>
            <div className="slip">
              <dl className="totals">
                <div className="lead">
                  <dt>{data.decision ? "Recommended payable" : "Payable"}</dt>
                  <dd className="big">{money(made.payable)}</dd>
                </div>
                <div className="lead">
                  <dt>Recommendation</dt>
                  <dd className="tags">
                    <DecisionTag decision={made.decision} /> <FlagTags flags={made.flags} />
                  </dd>
                </div>
                <PaidShare payable={made.payable} billed={made.billed} />
                <div>
                  <dt>Billed</dt>
                  <dd>{money(made.billed)}</dd>
                </div>
                <div>
                  <dt>Claim type</dt>
                  <dd>{CLAIM_TYPE[made.claim_type]}</dd>
                </div>
                <div>
                  <dt>Core</dt>
                  <dd>
                    {data.core ? words(data.core.state) : "Not sent"}
                    {data.core?.reference_number && (
                      <span className="note"> {data.core.reference_number}</span>
                    )}
                  </dd>
                </div>
              </dl>
              {made.reason && <p className="reason">{made.reason}</p>}
              <Network
                claim={data}
                busy={action.busy}
                onSet={(network) => change("PUT", "network", { network })}
              />
            </div>
            {data.decision && <Decided made={data.decision} again={open} />}
            {data.core?.error && <Alert>Core system: {data.core.error}</Alert>}
            {(mayDecide || mayChange || data.core?.can_retry) && (
              <div className="actions">
                {mayDecide && (
                  <button type="button" className="primary" onClick={() => setDeciding("accept")}>
                    Accept <kbd>A</kbd>
                  </button>
                )}
                {(mayDecide || mayChange) && (
                  <button type="button" onClick={() => setDeciding("override")}>
                    {mayChange ? "Change the decision" : "Override"} <kbd>O</kbd>
                  </button>
                )}
                {mayDecide && made.decision !== "query" && (
                  <button type="button" onClick={() => setDeciding("query")}>
                    Send back
                  </button>
                )}
                {data.core?.can_retry && (
                  <button
                    type="button"
                    disabled={action.busy}
                    onClick={() => change("POST", "core/retry")}
                  >
                    Send to core again
                  </button>
                )}
              </div>
            )}
            {deciding && (
              <Decide
                claim={data}
                mode={deciding}
                onClose={() => {
                  setDeciding(null);
                  void reload(); // it may have been refused because the claim changed
                }}
                onDone={reload}
              />
            )}
            <Findings
              findings={data.findings}
              fields={data.fields}
              fraudClause={"7.4" in made.clauses}
              {...place}
            />
            {made.explanation && <InPlainWords told={made.explanation} />}
            <section className="part">
              <h2>
                Claim{" "}
                <span className="note keys">
                  <kbd>J</kbd> next, <kbd>K</kbd> previous
                </span>
              </h2>
              <Fields groups={groups.filter(isMain)} {...place} />
            </section>
            <section className="part">
              <h2>Bill lines</h2>
              <Lines lines={made.lines} {...place} />
            </section>
            <section className="part">
              <h2>How we got here</h2>
              <RunningTotal made={made} />
            </section>
            <PolicyCard claim={data} />
            <section className="part">
              <h2>Other details on the documents</h2>
              <Fields groups={groups.filter((group) => !isMain(group))} {...place} />
            </section>
            {Object.entries(made.clauses).map(([number, text]) => (
              <div popover="auto" id={`clause-${number}`} className="clause" key={number}>
                <h3>
                  Clause {number}, {data.policy?.plan}
                </h3>
                <blockquote>{text}</blockquote>
                <p className="note">Copied word for word from the policy. Press Esc to close.</p>
              </div>
            ))}
          </>
        )}
      </section>
    </main>
  );
}

/** How much of the bill is paid, as a bar. The amounts are written next to it. */
function PaidShare({ payable, billed }: { payable: string; billed: string }) {
  const share = Number(billed) > 0 ? Math.min(1, Number(payable) / Number(billed)) : 0;
  return (
    <div className="share" aria-hidden="true">
      <i style={{ transform: `scaleX(${share})` }} />
    </div>
  );
}

const NETWORK_SOURCE = {
  request: "came with the claim",
  hospital: "set by an officer on an earlier claim from this hospital",
  officer: "set by an officer",
};

function Network(props: { claim: Case; busy: boolean; onSet: (network: boolean) => void }) {
  const { network, network_source, can_set_network } = props.claim;
  const says = { true: "In the network", false: "Not in the network", null: "Not known" };
  return (
    <p className="network">
      Hospital network: <strong>{says[`${network}`]}</strong>{" "}
      {network_source && <span className="note">{NETWORK_SOURCE[network_source]}</span>}
      {can_set_network &&
        [true, false]
          .filter((choice) => choice !== network)
          .map((choice) => (
            <button
              type="button"
              disabled={props.busy}
              onClick={() => props.onSet(choice)}
              key={String(choice)}
            >
              {network === null ? says[`${choice}`] : `Change to “${says[`${choice}`]}”`}
            </button>
          ))}
    </p>
  );
}

function InPlainWords({ told }: { told: Explanation }) {
  const clauses = Object.entries(told.clauses);
  return (
    <section className="told">
      <h2>In plain words</h2>
      {told.summary && <p>{told.summary}</p>}
      {clauses.length > 0 && (
        <ul>
          {clauses.map(([number, note]) => (
            <li key={number}>
              <Clauses numbers={[number]} /> {note.meaning} <q>{note.quote}</q>
            </li>
          ))}
        </ul>
      )}
      <p className="note">
        Written by AI after the amount was worked out. Quotes and figures were checked against the
        policy and the steps below.
      </p>
    </section>
  );
}

function Decided({ made, again }: { made: OfficerDecision; again: boolean }) {
  return (
    <div className="decided">
      <strong>
        {again ? "Earlier decision" : "Decided"} by {made.officer}:
      </strong>{" "}
      <DecisionTag decision={made.decision} /> <strong>{money(made.payable)}</strong>{" "}
      <span className="note">
        {made.action === "approve" ? "as recommended" : "changed by the officer"}, {time(made.at)}
      </span>
      {again && <p>The claim was sent again after that, so it needs a new decision.</p>}
      {made.reason && <p>Reason: {made.reason}</p>}
      {made.line_changes.length > 0 && (
        <ul>
          {made.line_changes.map((line) => (
            <li key={line.line}>
              {line.label}: {money(line.before)} to {money(line.after)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

interface Showing {
  shown: Place | null;
  show: (place: Place) => void;
  source: (place: Place) => string;
}

function samePlace(a: Place, b: Place | null): boolean {
  return Boolean(b?.box) && a.page_id === b?.page_id && String(a.box) === String(b?.box);
}

/** A value that opens its place on the scan. */
function Source(props: Showing & { place: Place; children: ReactNode }) {
  if (!props.place.page_id) return <span>{props.children}</span>;
  return (
    <button
      type="button"
      className="source"
      aria-current={samePlace(props.place, props.shown)}
      title={`Show on ${props.source(props.place).toLowerCase()}`}
      onClick={(event) => {
        event.stopPropagation();
        props.show(props.place);
      }}
    >
      {props.children}
    </button>
  );
}

function Clauses({ numbers }: { numbers: string[] }) {
  return numbers.map((number) => (
    <button
      type="button"
      className="chip"
      popoverTarget={`clause-${number}`}
      key={number}
      onClick={(event) => event.stopPropagation()}
    >
      § {number}
    </button>
  ));
}

function Progress({ claim }: { claim: Case }) {
  const at = STEPS.findIndex(([name]) => name === claim.run.step);
  return (
    <div role="status">
      <p>{progress({ status: claim.status, step: claim.run.step })}…</p>
      <ol className="steps">
        {STEPS.map(([name, label], index) => (
          <li key={name} aria-current={index === at ? "step" : undefined}>
            {index < at && <Icon name="check" />}
            {label}
          </li>
        ))}
      </ol>
    </div>
  );
}

const SEVERITY = { flag: "Suspected fraud", issue: "Needs a check", info: "Good to know" };
const SEVERITY_ICON = { flag: "flag", issue: "look", info: "info" } as const;

function Findings({
  findings,
  fields,
  fraudClause,
  ...place
}: Showing & { findings: Finding[]; fields: Field[]; fraudClause: boolean }) {
  if (!findings.length) return <p className="note">No fraud flags and nothing left to check.</p>;
  return (
    <ul className="findings" aria-label="Findings">
      {findings.map((finding) => (
        <li data-kind={finding.severity} key={finding.code + finding.message}>
          <Icon name={SEVERITY_ICON[finding.severity]} />
          <strong>{SEVERITY[finding.severity]}</strong> {finding.message}{" "}
          {finding.severity === "flag" && fraudClause && <Clauses numbers={["7.4"]} />}
          {finding.other_claim && (
            <button
              type="button"
              className="source"
              onClick={() => navigate(`/claims/${finding.other_claim?.id}`)}
            >
              Open {finding.other_claim.claim_id}
            </button>
          )}
          <span className="places">
            {fields
              .filter((field) => SHOWN_BY[finding.code]?.includes(field.name) && field.page_id)
              .map((field, index) => (
                <Source {...place} place={field} key={index}>
                  {LABELS[field.name]}: {fieldValue(field)} ({place.source(field).toLowerCase()})
                </Source>
              ))}
          </span>
        </li>
      ))}
    </ul>
  );
}

function Fields({ groups, ...place }: Showing & { groups: Group[] }) {
  return (
    <table className="fields">
      <tbody>
        {groups.map(({ name, main, others }) => (
          <tr key={name}>
            <th scope="row">{LABELS[name]}</th>
            <td>
              {main ? (
                <>
                  <Source {...place} place={main}>
                    {fieldValue(main)}
                  </Source>{" "}
                  <Sure field={main} />
                </>
              ) : (
                NEEDED.includes(name) && <span className="missing">Not found</span>
              )}
              {others.map((other) => (
                <div className="other" key={other.value}>
                  {main ? "Also read: " : ""}
                  {other.places.map((field, index) => (
                    <Source {...place} place={field} key={index}>
                      {index === 0
                        ? `${other.value} (${place.source(field).toLowerCase()})`
                        : `(${place.source(field).toLowerCase()})`}
                    </Source>
                  ))}
                </div>
              ))}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Sure({ field }: { field: Field }) {
  if (field.name === "total_billed") return <span className="note">sum of the bill lines</span>;
  if (field.method === "derived") return <span className="note">worked out, not printed</span>;
  if (field.confidence === "low")
    return (
      <span className="tag" data-kind="query">
        Unsure
      </span>
    );
  return null;
}

const POLICY_SOURCE = {
  core: "from the core system",
  old_copy: "from an older copy; the core could not be reached",
  id_card: "from the ID card; the core could not be reached",
};

function PolicyCard({ claim }: { claim: Case }) {
  const policy = claim.policy;
  if (!policy) return null;
  const rows: [string, string | null][] = [
    ["Plan", policy.plan],
    ["Member", policy.member_name],
    ["Age", policy.age === null ? null : String(policy.age)],
    ["Sum insured", policy.sum_insured && money(policy.sum_insured)],
    ["First started", policy.first_start && date(policy.first_start)],
  ];
  return (
    <section className="part">
      <h2>
        Policy <span className="note">{POLICY_SOURCE[policy.source]}</span>
      </h2>
      <table className="fields">
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}>
              <th scope="row">{label}</th>
              <td>{value ?? <span className="missing">Not known</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Lines({ lines, ...place }: Showing & { lines: Line[] }) {
  if (!lines.length) return <p className="missing">No bill lines were read.</p>;
  return (
    <table className="lines">
      <thead>
        <tr>
          <th>Item</th>
          <th className="number">Billed</th>
          <th className="number">Payable</th>
          <th>Why</th>
        </tr>
      </thead>
      <tbody>
        {lines.map((line, index) => (
          <tr key={index} className="clickable" onClick={() => line.page_id && place.show(line)}>
            <td>
              <Source {...place} place={line}>
                {line.label}
              </Source>
              {line.confidence === "low" && (
                <span className="tag" data-kind="query">
                  Unsure
                </span>
              )}
            </td>
            <td className="number">{money(line.billed)}</td>
            <td
              className="number"
              data-less={line.payable !== line.billed && Number(line.payable) < Number(line.billed)}
            >
              {money(line.payable)}
            </td>
            <td>
              {line.reason} <Clauses numbers={line.clauses} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RunningTotal({ made }: { made: NonNullable<Case["recommendation"]> }) {
  return (
    <table className="lines">
      <thead>
        <tr>
          <th>Step</th>
          <th className="number">Change</th>
          <th className="number">Total</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>Billed</td>
          <td />
          <td className="number">{money(made.billed)}</td>
        </tr>
        {made.steps.map((step, index) => (
          <tr key={index}>
            <td>
              <strong>{step.label}.</strong> {step.reason} <Clauses numbers={step.clauses} />
            </td>
            <td className="number">{money(step.change)}</td>
            <td className="number">{money(step.total)}</td>
          </tr>
        ))}
        <tr className="sum">
          <td>Payable (rules {made.ruleset_version})</td>
          <td />
          <td className="number">{money(made.payable)}</td>
        </tr>
      </tbody>
    </table>
  );
}
