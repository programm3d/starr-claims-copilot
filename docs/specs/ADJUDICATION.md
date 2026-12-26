# Adjudication

`reference/rules_reference.py` is the executable version of this spec. It matches all 20 gold claims exactly: decision, amount, clauses, dates, diagnosis and total. The production engine must agree with it on all 60 fixtures.

## Inputs

- From documents: line items, room type, room rate, room days, admission, discharge, diagnosis, printed ages.
- From the core: plan, age, sum insured, first policy start date. **The core wins over the ID card.** A difference between them is a finding.

## Plan parameters

| | Smart Health | Family Floater | Senior Care | Clause |
|---|---|---|---|---|
| Normal room, per day | 1% of sum insured | ₹6,000 | ₹5,000 | 4.1 |
| ICU, per day | 2% of sum insured | ₹12,000 | ₹10,000 | 4.1 |
| Cataract, per eye | ₹40,000 | ₹35,000 | ₹30,000 | 4.3 |
| Co-pay | 10% if aged 61+ at admission | none | 20% always | 6.1 |
| From 1 Jan 2027: co-pay outside the network | 15% | 15% | 15% | 1.2 |
| From 1 Jan 2027: most co-pay in total | 30% | 30% | 30% | |

Same for all plans: 30-day initial wait except accidents (3.1), 24-month wait for listed treatments (3.2), proportionate deduction (4.2), non-payables (5.1).

These are in `backend/app/rules/data/rules-<version>.yaml`, one whole file for each version. `ruleset_for` picks the version by admission date: 2026.1, or 2027.1 from 1 Jan 2027. Never edit a version that has decided claims. A co-pay rule can carry the conditions `min_age` and `network`. Day care and the network co-pay are explained in [CHANGE_REQUEST](../CHANGE_REQUEST.md).

## Order of operations

1. **Billed** = sum of all line items.
2. **Waiting periods.** If admission is before first start + 24 calendar months and the diagnosis is on the 3.2 list: reject, clause 3.2. Otherwise, if admission is less than 30 days after first start and it is not an accident: reject, clause 3.1.
3. **Non-payables** (5.1): the eight listed items pay 0.
4. **Room rent** (4.1, 4.2), not for day care: `ratio = min(1, limit / rate)`. Multiply room rent, nursing, doctor visits, surgeon, anaesthetist and OT by the ratio. **Round each line half up.** Pharmacy, implants, consumables and diagnostics are not reduced.
5. **Cataract sub-limit** (4.3): cap the claim total.
6. **Co-pay** (6.1, and 1.2 outside the network) on what is left. The percentages are added, then limited to 30%.
7. **Sum insured** (1.3): cap the total.
8. Round to whole rupees.

Worked example, CLM010 (Family Floater, room ₹10,800, limit ₹6,000, ratio 0.5556):

| Line | Billed | Payable |
|---|---|---|
| Room rent | 43,200 | 24,000 |
| Nursing | 3,200 | 1,778 |
| Doctor visits | 4,800 | 2,667 |
| Pharmacy, diagnostics, consumables | 15,700 | 15,700 |
| Three non-payables | 1,200 | 0 |
| **Total** | **68,100** | **44,145** |

## Decision

Check in this order:

1. Any fraud flag, or missing or low-confidence required data: `query`. Payable is still computed.
2. Payable is 0: `reject`.
3. Payable / billed ≥ `APPROVE_RATIO` (0.95): `approve`.
4. Otherwise `partial`.

`APPROVE_RATIO` is **inferred**, see DECISIONS Q2.

## Clauses cited

- 5.1 if any non-payable item was removed; 4.1 and 4.2 if the ratio is below 1; 4.3 only if the cap reduced the amount; 6.1 if co-pay applied; 1.2 if the network co-pay applied.
- On a waiting-period reject, cite only 3.1 or 3.2.
- Fraud flags mention clause 7.4 in the reason text. Gold does not put it in `policy_clauses`.

## A reason on every line

Each line stores billed, payable, clause IDs and a sentence built by a template, for example: "Reduced to 55.56% because the room rate of ₹10,800 is above the ₹6,000 limit (4.1, 4.2)." Claim-level steps (cataract cap, co-pay, sum insured) are separate rows in the trace, so the column always adds up to the final amount.

## What the LLM does here

- **Suggest what an unfamiliar bill item is** (`extraction/items.py`): a category from a fixed list, or `unknown`. Only for names that neither the list nor the known words cover, so most claims never need it. The amount is worked out with the suggestion, but the claim is always a `query` with the issue `item_suggested`, and the line says that AI suggested the type. Without an answer the item stays `unknown` and is not paid. Unknown diagnoses are not mapped: they go to an officer.
- **Explain** (`explain/explain.py`): a separate step after the claim is ready, so nothing waits for it and nothing it writes can change the result. It gets the plan, amounts, steps and cited clauses, but no name, claim number, policy number or diagnosis. Item names are sent only if they are made of known words, because other text on a bill could be an instruction. It returns a summary, and for each cited clause a meaning and a verbatim quote.
- **Check the citation in code**: each quote must appear in that plan's wording, after whitespace is normalised, under that clause. It must also be cited by this claim and be at least four words long. If not, drop the entry; the template sentence is on screen anyway. Every rupee figure, percentage and number in the summary must appear in the trace, or the summary is dropped. A meaning may also use the figures of its own clause. Figures in words ("one lakh") are refused, and so is a summary that states a decision. What was dropped is in the audit trail.
- **Not checked**: whether the wording itself is right. A true figure in a false sentence would pass, so the screen says that AI wrote it.

`clauses.yaml` holds the policy text by wording and clause, with page numbers. Rebuild it with `python -m tools.build_clauses`; a test fails if it differs from the PDFs.

## Edge cases to test

- Exactly 24 months and exactly 30 days after start; start on 29 Feb.
- Age 60, 61 and 62. Use the core's `Age`; printed age can be one year ahead of DOB.
- Room rate equal to the limit. ICU on each plan. A bill with both ICU and normal days (none in the pack): apply each segment's ratio to its own rent, and `query` if other lines cannot be split.
- Room rate missing: use room rent / days. Still unknown: `query`.
- Cataract below the cap: no 4.3. Both eyes: the cap is per eye, so `query` unless the documents clearly say bilateral.
- Fracture within 30 days: 3.1 does not apply.
- 5.2 exclusions (cosmetic treatment, self-inflicted injury, treatment abroad): `query` with the clause cited, never an automatic reject.
- Stay under 24 hours (1.1): Annexure II is not supplied, so `query`.
