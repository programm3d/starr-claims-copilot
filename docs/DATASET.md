# What is in the claims pack

Based on OCR of all 286 claim files, arithmetic checks on every bill, and reading the unclear ones by eye. Values are in `fixtures/transcribed_claims.json`.

**Trust level of the fixture.** For 58 claims the line items add up to the printed total. The other two (CLM008, CLM041) are genuine mismatches, checked by eye. Names, dates and card details for claims 21 to 60 were OCR'd and cross-checked between documents, not each read by eye. Prescription and lab contents are not transcribed.

## Shape

- 60 claims, 286 files: 144 PDFs and 142 JPGs. Every file is one page. PDFs hold a single image and no text layer.
- 48 claims have one bill, 12 have the bill page twice. Every claim has exactly one discharge summary, member ID card and handwritten prescription; 34 have a lab report.
- File names and order say nothing about content.
- Scans are speckled and rotated by a few degrees. Photos have a coloured background and stronger tilt.
- 58 distinct policy numbers. Two are reused, both in duplicate-bill fraud.

| Document | Fields |
|---|---|
| Bill | Hospital, GSTIN, bill no, bill date, patient, age/sex, policy no, admitted, discharged, room (`Single room @ Rs 5,000/day x 6` or `ICU @ ...`), line items, TOTAL |
| Discharge summary | Hospital, name, age, sex, IP no, admission, discharge, diagnosis with ICD code, procedure, doctor |
| ID card | Member, policy no, plan, DOB, sum insured |
| Prescription | Doctor and hospital printed; name, date and drugs handwritten, in English |
| Lab report | Patient, collection date, four values |

No document is in Hindi, so the Hindi bonus needs test documents we make ourselves.

## Vocabulary

- **Plans**: Starr Smart Health (32), Starr Senior Care (16), Starr Family Floater (12). Sum insured is 300,000, 500,000 or 1,000,000.
- **Diagnoses**: cataract (16), pneumonia (9), typhoid fever (8), kidney stones (7), fracture of radius (6), dengue fever (5), inguinal hernia (5), acute appendicitis (4).
- **Payable items**: room rent, nursing charges, doctor visit charges, surgeon fees, anaesthetist fees, OT charges, implants, pharmacy, diagnostics, consumables.
- **Non-payable items**: exactly the eight in clause 5.1.

Hidden claims may go beyond this: knee replacement and hysterectomy are in clause 3.2 but not in the pack.

## Planted fraud

| Claim | Signal | Evidence |
|---|---|---|
| CLM008 (gold) | `total_mismatch` | Lines add to 57,250, printed 97,250 |
| CLM016 (gold) | `impossible_dates` | Admitted 16 Oct, discharged 14 Oct, on bill and discharge summary |
| CLM023 | `name_age_mismatch` | Bill and ID: Rekha Bhatt, 51. Discharge: Rekha Rao, 37 |
| CLM032 | `duplicate_bill` | Bill SUN/2026/91722, already in CLM004 |
| CLM041 | `total_mismatch` | Lines add to 81,700, printed 103,700 |
| CLM049 | `name_age_mismatch` | Bill and ID: Ramesh Pillai, 61. Discharge: Ramesh Joshi, 47 |
| CLM056 | `duplicate_bill` | Bill CIT/2026/30544, already in CLM021 |

Only CLM008 and CLM016 are confirmed by gold. The rest are our reading.

## False-alarm traps

- **Same bill page twice in one claim**: CLM007, 019, 024, 026, 032, 033, 036, 040, 043, 044, 048, 059. Gold approves CLM007.
- **Printed age is one more than the age worked out from DOB**: CLM002, 031, 047, 053, 059. Printed age looks like year minus birth year. Allow ±1.
- **GSTIN and IP number differ** between the two copies of a reused bill. Match on bill number.
- **GSTIN starts with 27 for every hospital**, in any state. Not a signal.
- **Drugs do not fit the diagnosis** (eye drops for pneumonia). The generator is random. Not a signal.

## What gold teaches beyond the policy text

1. Round each reduced line to the nearest rupee, then add.
2. `approve` covers small non-payable deductions: payable/billed from 0.985 up is approved, 0.909 (CLM002) is partial. We use 0.95. The true cut-off is somewhere in between, and five unlabelled claims fall in that gap (CLM029, 047, 048, 054, 057).
3. `total_billed` is the sum of the lines.
4. For impossible dates, gold gives discharge = admission + room days, here 17 Oct.
5. A fraud flag gives `query`, with the payable amount still computed.
6. Gold has **no reject**. Waiting periods need `FirstPolicyStartDate`, which only the core has. 23 of the 40 unlabelled claims have a clause 3.2 diagnosis, so expect rejections there. With the core records (fetched 23 Dec), nine are rejected under 3.2.

## OCR notes

The built-in Windows OCR classified all 286 pages correctly by keyword. Printed text was mostly right; errors were dropped amounts, `00` read as `oo`, `Iyer` read as `lyer`, and the seven-digit sum insured missed on all 17 cards that have it. The arithmetic check caught every amount error. Handwriting was unreliable. This engine is not available on Linux; the replacement and its results are in DECISIONS, D19.
