# Evals and tests

`make eval` must work on a clean checkout and write `evals/reports/<date>-<ruleset>.json` and `.md`. Commit the reports we quote.

## Suites

| Suite | Input | Needs | Shows |
|---|---|---|---|
| `rules` | Fixtures | Nothing | Rules are right. Runs in CI |
| `offline` | Pack images, saved LLM responses | Nothing | Whole pipeline, repeatable. Runs in CI |
| `live` | Pack images | Bedrock | Real accuracy, cost, latency |
| `hook` | Pack through the deployed test hook | Deployment | What the graders will see |
| `change_request` | `evals/change_request.json`, worked out by hand | Nothing | The new claim type and co-pay. Built: `python -m tools.evals`, with `--only 2026.1` for the numbers before |

## Metrics

- **Field F1** for each of the five fields and overall. Exact match after normalising case, spaces and dates. A wrong value is one false positive and one false negative; a missing one is a false negative.
- **Line items**: F1 on (category, amount).
- **Payable error**: share exact, mean absolute error in rupees, largest error.
- **Decision accuracy**, with a confusion matrix.
- **Citations**: precision and recall of clause IDs against gold; share of quotes found verbatim.
- **Fraud**: precision and recall per code. Labels are gold for claims 1 to 20 and ours for the rest; report the two separately.
- **Cost** per claim in rupees, and **latency** per step (median, 90th percentile).

Keep results on the 20 gold claims apart from results on our own labels. The 20 gold claims were used to work out the rules, so say so in the README: the score on them is not evidence for unseen claims. To test extraction honestly, generate claims with new names, amounts and layouts (T10).

## Gates before each deploy

- `rules`: 20/20 exact.
- `offline`: decision accuracy at least 19/20, payable exact at least 19/20.
- Fraud on the pack: all 7 caught, no false alarms.
- Contract tests for the test hook pass.

## Tests by layer

- Unit: rules (every edge case in ADJUDICATION), fraud, normalisers.
- Property: payable is between 0 and billed; a higher room rate never raises the payable amount; line order does not matter.
- Contract: test hook, SOAP adapter against the fake core.
- Robustness: worker killed mid-step, LLM timeout, LLM returns bad JSON, core down, corrupt PDF, 0-byte file, blank page, rotated photo.
- End to end: upload, process, override, submit, reconcile, check the audit trail.
