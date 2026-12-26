import { type FormEvent, useEffect, useRef, useState } from "react";
import { api, type Queue, type QueueRow } from "./api";
import { age, money, time, words } from "./format";
import { navigate, useAction, useKeys, useLoad } from "./hooks";
import { CLAIM_TYPE, Alert, DECISION, DecisionTag, FlagTags, Link, Loading, progress } from "./parts";

const REFRESH_SECONDS = 5;
const NO_FILTER = { q: "", status: "", decision: "", flagged: "", source: "", mine: "" };
type Filters = typeof NO_FILTER;

export async function openNextClaim(tellNone: (message: string) => void) {
  const { id } = await api<{ id: string | null }>("POST", "/claims/next");
  if (id) navigate(`/claims/${id}`);
  else tellNone("No unassigned claim is ready.");
}

export function QueueView() {
  // The address keeps the filters, so Back from a claim returns to the same list.
  const [filters, setFilters] = useState<Filters>(() => ({
    ...NO_FILTER,
    ...Object.fromEntries(new URLSearchParams(location.search)),
  }));
  const [page, setPage] = useState(1);
  const used = Object.entries(filters).filter(([name, value]) => name in NO_FILTER && value);
  const search = new URLSearchParams(used).toString();
  const { data, error } = useLoad<Queue>(
    `/claims?${new URLSearchParams([...used, ["page", String(page)]])}`,
    () => REFRESH_SECONDS,
  );
  const next = useAction();
  const upload = useRef<HTMLDialogElement>(null);
  const takeNext = () => next.run(() => openNextClaim(next.setProblem));
  useKeys({ n: takeNext });

  useEffect(() => {
    document.title = "Claims queue";
    history.replaceState(null, "", search ? `/?${search}` : "/");
  }, [search]);

  const set = (name: keyof Filters, value: string) => {
    setFilters((was) => ({ ...was, [name]: value }));
    setPage(1);
  };
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <main className="queue">
      <div className="toolbar">
        <h1>Claims queue</h1>
        <button type="button" onClick={() => upload.current?.showModal()}>
          Add a claim
        </button>
        <button type="button" className="primary" disabled={next.busy} onClick={takeNext}>
          Next claim <kbd>N</kbd>
        </button>
      </div>
      <Alert>{next.problem}</Alert>
      <form className="filters" role="search" onSubmit={(event) => event.preventDefault()}>
        <label>
          Search
          <input
            type="search"
            placeholder="Claim, policy or patient"
            value={filters.q}
            onChange={(event) => set("q", event.target.value)}
          />
        </label>
        <Choice
          label="Status"
          value={filters.status}
          onChange={(v) => set("status", v)}
          options={[
            ["", "All open"],
            ["ready", "Ready"],
            ["processing", "Processing"],
            ["failed", "Failed"],
            ["decided", "Decided"],
          ]}
        />
        <Choice
          label="Recommendation"
          value={filters.decision}
          onChange={(v) => set("decision", v)}
          options={[["", "Any"], ...Object.entries(DECISION)]}
        />
        <Choice
          label="Fraud flags"
          value={filters.flagged}
          onChange={(v) => set("flagged", v)}
          options={[
            ["", "Any"],
            ["true", "Flagged"],
            ["false", "Not flagged"],
          ]}
        />
        <Choice
          label="Source"
          value={filters.source}
          onChange={(v) => set("source", v)}
          options={[
            ["", "Any"],
            ["upload", "Upload"],
            ["eval", "Eval"],
          ]}
        />
        <Choice
          label="Officer"
          value={filters.mine}
          onChange={(v) => set("mine", v)}
          options={[
            ["", "Anyone"],
            ["true", "Mine"],
          ]}
        />
      </form>
      <Alert>{error}</Alert>
      {!data && !error && <Loading rows={10} />}
      {data?.total === 0 && (
        <p className="empty">
          {used.length
            ? "No claims match these filters."
            : "The queue is empty. New claims appear here by themselves."}
        </p>
      )}
      {data && data.total > 0 && (
        <>
          <div className="scroll" role="region" aria-label="Claims" tabIndex={0}>
            <table className="claims">
              <thead>
                <tr>
                  <th scope="col">Claim</th>
                  <th scope="col">Patient</th>
                  <th scope="col">Plan</th>
                  <th scope="col" className="number">
                    Billed
                  </th>
                  <th scope="col" className="number">
                    Payable
                  </th>
                  <th scope="col">Recommendation</th>
                  <th scope="col">Age</th>
                  <th scope="col">Status</th>
                  <th scope="col">Core</th>
                  <th scope="col">Officer</th>
                </tr>
              </thead>
              <tbody>
                {data.claims.map((claim) => (
                  <Row claim={claim} key={claim.id} />
                ))}
              </tbody>
            </table>
          </div>
          <div className="pager">
            <span>{data.total === 1 ? "1 claim" : `${data.total} claims`}, oldest first</span>
            {pages > 1 && (
              <>
                <button type="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                  Previous
                </button>
                <span>
                  Page {page} of {pages}
                </span>
                <button type="button" disabled={page >= pages} onClick={() => setPage(page + 1)}>
                  Next page
                </button>
              </>
            )}
          </div>
        </>
      )}
      <dialog ref={upload} aria-labelledby="upload-title">
        <Upload onClose={() => upload.current?.close()} />
      </dialog>
    </main>
  );
}

function Row({ claim }: { claim: QueueRow }) {
  const made = claim.recommendation;
  return (
    <tr onClick={() => navigate(`/claims/${claim.id}`)} className="clickable">
      <td>
        <Link to={`/claims/${claim.id}`}>{claim.claim_id}</Link>
        {claim.source !== "upload" && <span className="note"> {claim.source}</span>}
      </td>
      <td>{claim.patient ?? "–"}</td>
      <td>{claim.plan ?? "–"}</td>
      <td className="number">{made ? money(made.billed) : "–"}</td>
      <td className="number pay">{made ? money(made.payable) : "–"}</td>
      <td>
        <span className="tags">
          {made ? <DecisionTag decision={made.decision} /> : "–"}
          {made && <FlagTags flags={made.flags} />}
          {made?.claim_type === "daycare" && <span className="tag">{CLAIM_TYPE.daycare}</span>}
        </span>
        {claim.final?.action === "override" && (
          <div className="note">
            Officer: {DECISION[claim.final.decision]}, {money(claim.final.payable)}
          </div>
        )}
      </td>
      <td className="nowrap" title={time(claim.received_at)}>
        {age(claim.received_at)}
      </td>
      <td>
        <span className="status" data-status={claim.status}>
          {progress(claim)}
        </span>
      </td>
      <td>{claim.core ? words(claim.core) : "–"}</td>
      <td>{claim.assigned_to ?? "–"}</td>
    </tr>
  );
}

function Choice(props: {
  label: string;
  value: string;
  options: [value: string, text: string][];
  onChange: (value: string) => void;
}) {
  return (
    <label>
      {props.label}
      <select value={props.value} onChange={(event) => props.onChange(event.target.value)}>
        {props.options.map(([value, text]) => (
          <option value={value} key={value}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
}

function Upload({ onClose }: { onClose: () => void }) {
  const { busy, problem, run } = useAction();
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => {
      const { id } = await api<{ id: string }>("POST", "/claims", form);
      navigate(`/claims/${id}`);
    });
  };
  return (
    <form className="stack" onSubmit={submit}>
      <h2 id="upload-title">Add a claim</h2>
      <label>
        Policy number
        <input name="policy_number" required maxLength={200} autoComplete="off" />
      </label>
      <label>
        Documents (PDF, JPEG or PNG, up to 40 files of 25 MB)
        <input name="files" type="file" multiple required accept=".pdf,.jpg,.jpeg,.png" />
      </label>
      <Alert>{problem}</Alert>
      <div className="buttons">
        <button type="button" onClick={onClose}>
          Cancel
        </button>
        <button type="submit" className="primary" disabled={busy}>
          {busy ? "Sending…" : "Send"}
        </button>
      </div>
    </form>
  );
}
