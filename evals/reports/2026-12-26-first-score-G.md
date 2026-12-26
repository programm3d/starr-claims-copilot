# First score of set G, 26 Dec 2026

Taken before the reader was changed because of this set. Kept as it was.

## Made-up claims, set G (48)

Truth: What was drawn. Drawn after the reader was finished; the reader was not changed for it.

| | Precision | Recall | F1 |
|---|---|---|---|
| Field patient name | 100.0% | 100.0% | 100.0% |
| Field admission date | 100.0% | 83.3% | 90.9% |
| Field discharge date | 100.0% | 83.3% | 90.9% |
| Field diagnosis | 100.0% | 66.7% | 80.0% |
| Field total billed | 95.8% | 95.8% | 95.8% |
| All five fields | 99.0% | 85.8% | 92.0% |
| Bill lines (category and amount) | 92.2% | 92.7% | 92.4% |
| Clauses cited | 100.0% | 78.1% | 87.7% |

- Payable amount: 30/48 exact, ₹10,794 off on average, ₹83,586 at most.
- Decision: 31/48 right.
- Wrong without an officer seeing it: 0.
- Sent to an officer though not needed: 17.

| Expected decision | Ours |
|---|---|
| approve | 1 approve, 3 query |
| partial | 6 partial, 14 query |
| query | 24 query |

| Fraud | Planted | Caught | False alarms |
|---|---|---|---|
| duplicate_bill | 6 | 4 | 0 |
| impossible_dates | 6 | 5 | 0 |
| total_mismatch | 6 | 5 | 0 |
| name_age_mismatch | 6 | 6 | 0 |
