# Explanations by the real LLM, 26 Dec 2026

Model `gemma4`, prompt `explain_v1`. Input: the finished results of the 20 gold claims, worked out from saved OCR words. All 20 match gold. The prompt was changed once after the first run, so the second run is not a fresh test. It covers 12 claims, chosen to include all with a problem in the first run.

| | First prompt | Final prompt |
|---|---|---|
| Claims | 20 | 12 |
| Summaries that passed the checks | 20 | 12 |
| Cited clauses explained | 43 of 45 | 33 of 33 |
| Quotes or figures dropped by the checks | 0 | 0 |
| Quotes on non-payable items that stop before the item in question | 1 | 0 |
| Items named that are not on the bill | 0 | 0 |
| Time for one claim, median | 1.2 s | 1.6 s |
| Cost of one claim | ₹0.043 | ₹0.055 |

- The two clauses missing at first were both 7.4, on fraud, on the two flagged claims (CLM008 and CLM016). The prompt now asks for every cited clause.
- Every text was also read by the AI coding agent that built this, not by an insurance expert. No false statement was found.
- The checks dropped nothing here, so this run does not show that they work. The tests with made-up quotes and figures do.
- Not covered: rejected claims, day care and the network co-pay, because gold has none.
