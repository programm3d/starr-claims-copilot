# First score of set E, 26 Dec 2026

Taken before the reader was changed because of this set. Kept as it was.

## Made-up claims, set E (48)

Truth: What was drawn. Drawn for this eval after the reader was finished; the reader was not changed for it.

| | Precision | Recall | F1 |
|---|---|---|---|
| Field patient name | 100.0% | 100.0% | 100.0% |
| Field admission date | 100.0% | 100.0% | 100.0% |
| Field discharge date | 100.0% | 95.8% | 97.9% |
| Field diagnosis | 100.0% | 66.7% | 80.0% |
| Field total billed | 83.3% | 83.3% | 83.3% |
| All five fields | 96.4% | 89.2% | 92.6% |
| Bill lines (category and amount) | 90.4% | 92.2% | 91.3% |
| Clauses cited | 100.0% | 96.7% | 98.3% |

- Payable amount: 40/48 exact, ₹5,354 off on average, ₹77,400 at most.
- Decision: 32/48 right.
- Wrong without an officer seeing it: 0.
- Sent to an officer though not needed: 16.

| Expected decision | Ours |
|---|---|
| approve | 1 approve, 2 query |
| partial | 7 partial, 14 query |
| query | 24 query |

| Fraud | Planted | Caught | False alarms |
|---|---|---|---|
| duplicate_bill | 6 | 5 | 0 |
| impossible_dates | 6 | 6 | 0 |
| total_mismatch | 6 | 5 | 0 |
| name_age_mismatch | 6 | 5 | 0 |
