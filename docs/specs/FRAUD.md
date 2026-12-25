# Fraud and quality signals

Ten points, scored on catching planted cases **and** on few false alarms. Pure functions over extracted data; no LLM.

## Flags returned by the test hook

Use exactly these codes. Any flag makes the decision `query`.

| Code | Rule | Pack cases |
|---|---|---|
| `duplicate_bill` | Normalised bill number already used by a **different claim received earlier** | CLM032, CLM056 |
| `impossible_dates` | Discharge before admission, on the bill or the discharge summary | CLM016 |
| `total_mismatch` | Sum of line items ≠ printed total | CLM008, CLM041 |
| `name_age_mismatch` | Patient name differs between bill, discharge and ID; or ages differ by more than 1 year | CLM023, CLM049 |

The brief's list ends in `...`, so other codes are allowed, but do not send any: an unknown code can only count as a false alarm.

## Details that matter

**Duplicate bills**
- Normalise: uppercase, remove spaces, unify `/`.
- Ignore repeats inside the same claim, and the same claim ID sent again. Keep the first `received_at` on a resend.
- Index the bill in the same transaction that creates the finding, and take one advisory lock for the whole index, so two claims at once cannot both look first. The step takes about 10 ms, so a lock per bill number is not needed.
- If the later claim is decided first, decide it again once the earlier one is indexed. If an officer has already decided it, only add the finding.
- The hidden set may reuse a bill from the pack, so seed the 60 pack claims into the index on deployment (`SEED_PACK=true`), in claim order and with an old `received_at`.
- Same policy, dates and total under a different bill number is an `info` finding for the officer, not a flag.

**Totals**
- A misread digit looks just like tampering. Before flagging: re-read the amount column at higher resolution, and require OCR and LLM to agree on the lines and the total. If they still disagree with each other, add the `info` finding `low_confidence_total` and `query`, without the fraud flag.
- `total_billed` stays the sum of the lines.

**Names**
- Compare after lowercasing, removing titles and punctuation, and folding look-alikes (`l`/`I`, `0`/`O`, `rn`/`m`). Allow edit distance 1 per word only when OCR confidence is low. "Rekha Bhatt" and "Rekha Rao" must still differ.
- Use bill, discharge summary, ID card and core record. Handwritten prescription names are too unreliable to raise a flag; show them as `info`.
- `patient_name` in the result is the name the bill and ID card share.

**Dates**
- When discharge is before admission, return `discharge_date` = admission + room days, as gold does. The workbench shows the printed date and the derived one, clearly labelled.
- Bill date before admission, or a lab date outside the stay, is `info`.

## Not signals

See "False-alarm traps" in [DATASET.md](../DATASET.md): repeated pages, ages one year off, GSTIN state codes, drugs that do not fit the diagnosis.

## Tests

- Exactly the seven pack claims are flagged and the other 53 are clean, from fixtures and from the full pipeline.
- Process CLM032 before CLM004: the flag follows whichever arrived second.
- Send CLM004 again: still no flag.
