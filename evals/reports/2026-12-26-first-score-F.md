# First score of set F, 26 Dec 2026

Taken before the reader was changed because of this set. Kept as it was.

## Made-up claims, set F (48)

Truth: What was drawn. Drawn after the reader was finished; the reader was not changed for it.

| | Precision | Recall | F1 |
|---|---|---|---|
| Field patient name | 100.0% | 100.0% | 100.0% |
| Field admission date | 100.0% | 50.0% | 66.7% |
| Field discharge date | 96.8% | 62.5% | 75.9% |
| Field diagnosis | 100.0% | 100.0% | 100.0% |
| Field total billed | 77.1% | 77.1% | 77.1% |
| All five fields | 94.0% | 77.9% | 85.2% |
| Bill lines (category and amount) | 86.3% | 88.1% | 87.2% |
| Clauses cited | 100.0% | 80.3% | 89.1% |

- Payable amount: 24/48 exact, ₹19,858 off on average, ₹84,150 at most.
- Decision: 28/48 right.
- Wrong without an officer seeing it: 0.
- Sent to an officer though not needed: 20.

| Expected decision | Ours |
|---|---|
| approve | 1 approve, 5 query |
| partial | 3 partial, 15 query |
| query | 24 query |

| Fraud | Planted | Caught | False alarms |
|---|---|---|---|
| duplicate_bill | 6 | 5 | 0 |
| impossible_dates | 6 | 3 | 0 |
| total_mismatch | 6 | 3 | 8 |
| name_age_mismatch | 6 | 5 | 0 |
