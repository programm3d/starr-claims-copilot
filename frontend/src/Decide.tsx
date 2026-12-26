import { type FormEvent, useEffect, useRef, useState } from "react";
import { api, type Case, type Decision } from "./api";
import { money } from "./format";
import { useAction } from "./hooks";
import { Alert, DECISION, DecisionTag } from "./parts";

export type Mode = "accept" | "override" | "query";

const MIN_REASON = 10;
const TITLE: Record<Mode, string> = {
  accept: "Accept the recommendation",
  override: "Decide differently",
  query: "Send back with a query",
};
const paise = (amount: string) => Math.round(Number(amount) * 100);
const typed = (amount: string) => (/^\d+(\.\d\d?)?$/.test(amount) ? paise(amount) : null);

/**
 * Shows the claim as it was when the dialog opened, and sends that version. If the claim has
 * changed since, the server refuses, so nobody decides on something they have not seen.
 */
export function Decide({
  claim,
  mode,
  onClose,
  onDone,
}: {
  claim: Case;
  mode: Mode;
  onClose: () => void;
  onDone: () => Promise<void>;
}) {
  const [seen] = useState(claim);
  const made = seen.recommendation as NonNullable<Case["recommendation"]>;
  const now = seen.status === "decided" && seen.decision ? seen.decision : made;
  const dialog = useRef<HTMLDialogElement>(null);
  const { busy, problem, run } = useAction();
  const [decision, setDecision] = useState<Decision>(mode === "query" ? "query" : now.decision);
  const [lines, setLines] = useState<Record<number, string>>({});
  const [total, setTotal] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  useEffect(() => {
    dialog.current?.showModal();
    // Opening a dialog puts the focus on its first control, which could be Cancel.
    dialog.current?.querySelector<HTMLElement>("select, textarea, .primary")?.focus();
  }, []);

  const changed = made.lines.flatMap((line, index) => {
    const text = lines[index];
    if (text === undefined || typed(text) === paise(line.payable)) return [];
    return [{ index, line, amount: typed(text) }];
  });
  const moved = changed.reduce((sum, c) => sum + (c.amount ?? 0) - paise(c.line.payable), 0);
  const suggested = changed.length
    ? String(Math.max(0, Math.round((paise(made.payable) + moved) / 100)))
    : now.payable;
  const payable = decision === "reject" ? "0" : (total ?? suggested);
  const difference = Number(payable) - Number(made.payable);
  const flagged = made.flags.length > 0 || seen.findings.some((f) => f.severity === "flag");
  const pays = decision === "approve" || decision === "partial";
  const needsReason = mode !== "accept" || (flagged && pays);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const body =
        mode === "accept"
          ? { action: "approve" }
          : {
              action: "override",
              decision,
              payable_amount: Number(payable),
              line_overrides: changed.map((c) => ({ line: c.index, payable: lines[c.index] })),
            };
      await api("POST", `/claims/${seen.id}/decision`, {
        version: seen.version,
        reason: reason.trim() || null,
        ...body,
      });
      await onDone();
      onClose();
    });
  };

  return (
    <dialog
      ref={dialog}
      className={mode === "override" ? "wide" : undefined}
      aria-labelledby="decide-title"
      onClose={onClose}
    >
      <form className="stack" onSubmit={submit}>
        <h2 id="decide-title">
          {TITLE[mode]} for {seen.claim_id}
        </h2>
        {mode === "override" ? (
          <>
            <div className="pair">
              <label>
                Decision
                <select
                  value={decision}
                  onChange={(event) => setDecision(event.target.value as Decision)}
                >
                  {Object.entries(DECISION).map(([value, text]) => (
                    <option value={value} key={value}>
                      {text}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Payable in whole rupees
                <input
                  type="number"
                  min="0"
                  step="1"
                  required
                  disabled={decision === "reject"}
                  value={payable}
                  onChange={(event) => setTotal(event.target.value)}
                />
              </label>
            </div>
            {made.lines.length > 0 && (
              <details>
                <summary>Change bill lines{changed.length > 0 && ` (${changed.length})`}</summary>
                <table>
                  <thead>
                    <tr>
                      <th>Item</th>
                      <th className="number">Billed</th>
                      <th className="number">Payable</th>
                    </tr>
                  </thead>
                  <tbody>
                    {made.lines.map((line, index) => (
                      <tr key={index}>
                        <td>{line.label}</td>
                        <td className="number">{money(line.billed)}</td>
                        <td className="number">
                          <input
                            type="number"
                            min="0"
                            max={line.billed}
                            step="0.01"
                            required
                            aria-label={`Payable for ${line.label}`}
                            value={lines[index] ?? line.payable}
                            onChange={(event) =>
                              setLines((was) => ({ ...was, [index]: event.target.value }))
                            }
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="note">
                  The payable amount follows your changes until you type one. Co-pay and limits are
                  not worked out again, so check it.
                </p>
              </details>
            )}
          </>
        ) : (
          <p>
            <DecisionTag decision={decision} /> <strong>{money(payable)}</strong> of{" "}
            {money(made.billed)} billed
            {decision === "query" && ". The amount is provisional until the query is answered."}
          </p>
        )}
        {mode === "override" && (
          <p role="status" className="change">
            {difference === 0
              ? "Same amount as recommended"
              : `${money(String(Math.abs(difference)))} ${difference > 0 ? "more" : "less"} than recommended`}
            {decision !== made.decision &&
              `, and ${DECISION[decision].toLowerCase()} instead of ${DECISION[made.decision].toLowerCase()}`}
            .
          </p>
        )}
        {needsReason && (
          <label>
            {mode === "accept" ? "This claim has a fraud flag. Why should it be paid?" : "Reason"}
            <textarea
              required
              rows={3}
              minLength={MIN_REASON}
              maxLength={2000}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
        )}
        <p className="note">
          {seen.sends_to_core
            ? "This is sent to the core system."
            : "The decision is kept here and not sent to the core system: this is a test claim, or sending is switched off."}
        </p>
        <Alert>{problem}</Alert>
        <div className="buttons">
          <button type="button" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Saving…" : mode === "query" ? "Send back" : "Confirm"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
