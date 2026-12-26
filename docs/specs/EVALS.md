# Evals and tests

`make eval` works on a clean checkout, in seconds, and writes `evals/reports/<date>-all.md` and `.json`. It exits 1 if a gate fails, and runs in CI. Commit the reports we quote.

## Suites

| Suite | Input | Needs | Shows |
|---|---|---|---|
| Rules alone | Checked transcriptions, and `evals/change_request.json` worked out by hand | Nothing | Rules are right. `--only 2026.1` gives the numbers before the change request |
| Pack | Saved OCR words of all 60 claims | Nothing | Reading, fraud checks and rules together |
| Made-up claims, sets A to G | Saved OCR words of 288 claims in 37 layouts | Nothing | How layouts outside the pack are read |
| Scans, `--scans 20` | The scans of the gold claims | The claims pack | The same from the images, with time per step |
| Scans with the LLM, `--scans 20 --llm` | As above | An LLM in the settings. Costs money | Adds the cost per claim. Not run yet |
| Live site, `scripts/check_site.py --files` | Gold claims through the test hook | A deployment | What the graders will see |

Code: `tools/metrics.py` counts, `tools/suites.py` runs the claims, `tools/evals.py` reports. Amounts that gold does not give come from `reference/rules_reference.py`, written apart from the engine.

## Metrics

- **Field F1** for each of the five fields and overall. Exact match after normalising case, spaces and dates. A wrong value is one false positive and one false negative; a missing one is a false negative.
- **Line items**: F1 on (category, amount).
- **Payable error**: share exact, mean absolute error in rupees, largest error.
- **Decision accuracy**, with a confusion matrix.
- **Citations**: precision and recall of clause IDs. Quotes in explanations are not scored: one that is not verbatim is never shown, and the audit trail says what was dropped.
- **Fraud**: precision and recall per code. Labels are gold for claims 1 to 20 and ours for the rest; report the two separately.
- **Wrong without an officer**: claims decided by themselves with a wrong decision, amount or field. The number that matters most.
- **Cost** per claim in rupees, and **latency** per step (median, 90th percentile).

Keep results on the 20 gold claims apart from results on our own labels. The 20 gold claims were used to work out the rules, so say so in the README: the score on them is not evidence for unseen claims. The honest test of reading is the first score of a set: drawn after the reader was finished, scored before any change to it. Sets E, F and G each have one, kept in `evals/reports/2026-12-26-first-score-*.md`. All three have since been used to improve the reader, so their scores in newer reports only guard against getting worse. For new evidence draw a new set.

## Gates before each deploy

- Rules: gold 20/20 and every change request case exact.
- Gold through the reader: at least 19/20 decisions and 19/20 amounts.
- Fraud on the pack: all 7 caught, no false alarms.
- Made-up claims: no false fraud alarm.
- Made-up claims and the 40 pack claims without gold: nothing wrong without an officer.
- The contract tests of the test hook pass (`make test`).

## Tests by layer

- Unit: rules (every edge case in ADJUDICATION), fraud, normalisers.
- Property: payable is between 0 and billed; a higher room rate never raises the payable amount; line order does not matter.
- Contract: test hook, SOAP adapter against the fake core.
- Robustness: worker killed mid-step, LLM timeout, LLM returns bad JSON, core down, corrupt PDF, 0-byte file, blank page, rotated photo.
- End to end: upload, process, override, submit, reconcile, check the audit trail.
