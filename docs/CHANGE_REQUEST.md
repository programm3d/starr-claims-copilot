# Change request (M7)

12 points: shipped in time, evals updated. It unlocked in the portal on **23 Dec 2026, 10:00 AM**.

## Text from the portal

Read in the portal on 25 Dec 2026, evening. Word for word:

> **M7 Change request from Starr Health**
>
> Starr Health has approved two changes for its new policy year. They apply to claims with an admission date on or after 1 Jan 2027. Claims admitted before that keep today's rules, so your rules engine now needs a version by date.
>
> **1. New claim type: day-care procedures**
> A day-care claim is a treatment finished in under 24 hours that the policy pays without the usual 24-hour hospitalisation rule: cataract surgery, dialysis, chemotherapy, lithotripsy (kidney stones), tonsillectomy and endoscopic procedures.
> Treat a claim as day-care when the discharge summary says "day care" or "day-care", or the admission and discharge are on the same date.
> Room-rent capping and its proportionate deduction do not apply to day-care claims (there is no room stay). Non-payables (clause 5.1), waiting periods, the cataract sub-limit and co-pay still apply.
> Show the claim type in the officer workbench and in the decision reason.
>
> **2. New co-pay rule: treatment at a non-network hospital**
> A claim from a hospital outside Starr's network carries a 15% co-pay.
> The test hook already sends "network": true or false with every claim: use it. In the workbench, take it from the hospital and let the officer set it when it is unknown.
> Apply it after all other deductions, on top of any age co-pay (Smart 10% at 61+, Senior 20%), and never above 30% co-pay in total.
> Example: Senior plan, non-network hospital, ₹50,000 payable after deductions: 20% + 15% = 35%, capped at 30%, so ₹35,000 is paid.
>
> **What to ship**
> - Both changes in your rules engine (not in a prompt), with unit tests, including the 1 Jan 2027 cut-off.
> - A CHANGELOG entry: what changed, why, and the date you shipped it.
> - Your evals re-run with at least 5 new cases of your own (day-care, non-network, and both together), with before and after numbers in the README.
> - In the test hook result, add "claim_type": "inpatient" | "daycare". Everything else in the hook stays exactly as it is.
>
> The walkthrough will ask how you rolled this out without breaking claims already in the queue.

## Spec

Rules version **2027.1**, for admissions from 1 Jan 2027. Version 2026.1 is unchanged and still decides every earlier admission, whenever the claim arrives. Each version is a whole file in `backend/app/rules/data/`, so a new one cannot change an old one.

| Part | Rule |
|---|---|
| Which version | By the admission date the fraud checks settled on. If it could not be read, the date the claim was received; that claim is a `query` anyway |
| Claim type | `daycare` if the discharge summary says day care, day-care or daycare, or both dates are the same. "Not a day care" and "non-day-care" do not count. Under 2026.1 always `inpatient` |
| Day-care claim | No room limit and no proportionate deduction, and doubts about the room are dropped. Everything else applies as before |
| Day care with 2 or more nights | The summary and the dates disagree. Worked out as day care, but a `query` |
| Outside the network | 15% co-pay, added to the age co-pay, at most 30% together. After the cataract limit and before the sum insured |
| Network not known | Worked out without the 15%, but a `query` until an officer sets it |
| Clause for the 15% | 1.2, the only clause that defines a network hospital. The reason says where the percentage comes from. The policies have no clause for the co-pay itself |

Day-care treatments that were missing were added to the catalogue, for both versions: dialysis, chemotherapy, tonsillectomy, endoscopy, lithotripsy. A 2026 claim for one of these used to be a `query` because the diagnosis was unknown.

**Hospital.** Its name and place are read from the top of the bill. When an officer says whether it is in the network, the claim is worked out again at once and the answer is kept for later claims from that hospital. What the test hook sent always wins and cannot be changed.

## How it was rolled out

- **Claims waiting in the queue keep their recommendation.** It stores its rules version, and the date decides which version applies, so a 2026 claim gives the same result before and after.
- **A 2027 claim worked out by the old version cannot be decided by mistake.** The decision is refused and the officer is asked to press "Process again".
- **Old rows still read.** Recommendations without a claim type show as `inpatient`, and saved facts without the new fields still load.
- **The database only gains** one table and one column, so nothing is rewritten and the change can be undone. Tried on a database with old claims, forward and back.
- **The test hook gains one key**, `claim_type`. A test checks that nothing else changed.

Tests for this: `backend/tests/integration/test_change_request.py`.

## Checks

| Check | Result |
|---|---|
| 15 hand-worked cases, `evals/change_request.json` | 15 right. The code before the change: 3 |
| Gold | 20/20 before and after |
| All 60 pack claims moved 60 days later, against the independent reference | Equal in all six mixes of day care and network |
| 30 drawn and scanned day-care claims of 2027 (set D) | 29 right, 1 to an officer, none wrong |

## Times

| | |
|---|---|
| Opened in the portal | 23 Dec 2026, 10:00 |
| Read by us | 25 Dec 2026, evening |
| Built and tested | 25 Dec 2026 |
| Live | 25 Dec 2026, 23:01 IST |
