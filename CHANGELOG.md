# Changelog

Newest first. For rule changes give the ruleset version, effective date, who asked, and eval results before and after.

## Rules 2027.1, change request from Starr Health

Shipped to the live site on **25 Dec 2026**. Applies to admissions from **1 Jan 2027**; earlier admissions keep rules 2026.1.

- **Day-care claims.** Room limits and the proportionate deduction no longer apply when the discharge summary says day care, or admission and discharge are on the same date. Why: there is no room stay, and the policy pays these without 24 hours in hospital.
- **15% co-pay outside the network**, added to the age co-pay, at most 30% together. Why: Starr Health's rule for its new policy year.
- The claim type is in the workbench, the decision reason, the remarks to the core and the test hook (`claim_type`).
- The officer sets the hospital network when it is not known. Later claims from the same hospital use the answer.
- Claims already in the queue are not touched. A 2027 claim worked out with the old rules must be processed again before it can be decided.
- More treatments are known, for all dates: dialysis, chemotherapy, tonsillectomy, endoscopy, lithotripsy.

Evals, before and after: change request cases 3/15 and 15/15; gold 20/20 and 20/20.

## Decisions go to the sandbox core

- Since 27 Dec 2026 the live site sends officers' decisions on uploaded claims to the sandbox core. The first one was accepted at once and confirmed with the same reference and amount. Claims from the test hook are still not sent.

## Hardening

Found by attacking a local copy. Rules, amounts and the test hook's format have not changed.

- The test hook can no longer change a claim that an officer uploaded.
- Password guessing is limited, and very large requests are refused before they are read.
- Damaged, tiny or extremely narrow images no longer cost a claim its good pages.
- Slow file servers are cut off on time and do not hold up other claims.
- Long claims need much less memory: four with 120 pages each took 0.8 GB instead of 3 GB.
- Hidden characters, a missing page image, a full disk and a stopped database get a clear answer instead of a server error.
- Amounts of ₹10 crore or more are treated as misread.
- Browsers are told to use HTTPS only.
- Browsers ask for a newer page each time, so nobody sees the old site after an update.

## New look for the workbench

- All screens have one design: a new sign-in page, the payable amount first on a claim with a bar for the share of the bill, clearer flags and states, and drawn icons instead of text symbols. What the screens do has not changed.
- The decision dialog fits on phone screens.

## Before and after the change request, live by 26 Dec 2026

- With an LLM, the claim view explains the result and each cited clause in plain words. Quotes that are not in the policy and figures that are not in the result are dropped.
- With an LLM, an unfamiliar bill item gets a suggested type, and an officer checks it.
- `CORE_SUBMIT_ENABLED=false` keeps officers' decisions out of the core. The live site used it until 27 Dec 2026.
- The live site reads with an LLM as well as OCR.
- The OCR reader knows more wordings of labels, totals and items. Fewer false fraud alarms, and a bill or summary without a readable name goes to an officer.
- `make eval` measures the whole product and fails when it gets worse.
- When many claims arrive at once, the first ones are finished first instead of all at the end.
- Officers can accept a recommendation, override it with a reason, or send the claim back. The decision goes to the core once, with a button to send it again after a failure. Test claims are not sent.
- Audit trail for each claim, with a JSON download, and a metrics page with turnaround, step times, cost and all overrides.
- Deployment on one server with one script: HTTPS, daily database dumps, restart after a reboot, and a check to run from outside.
- Bills of the claims pack count as already used, so a new claim with one of them is flagged. `SEED_PACK=false` turns this off.
- Officer workbench: login, queue with filters, claim view where each value and bill line opens its place on the scan, clause texts, the steps from billed to payable, upload, and processing again.
- Claims are processed from files to a recommendation, and the test hook `POST /api/eval/claims` is live when switched on. Downloads from private addresses are blocked. Without the core, a claim ends as `query`.
- A name, date or age that only the LLM read, on one page, no longer raises a fraud flag. An officer looks instead.
- With the LLM, a total in unknown wording is no longer taken for a charge, and a room type, rate and days printed apart are put together if they give the printed rent.
- Pages are straightened before the LLM reads them, which stops it copying amounts one row off. It gets 40 seconds to answer, then OCR goes on alone.
- The LLM can run on Sarvam AI or Amazon Bedrock, chosen by `LLM_PROVIDER`.
- Core adapter: member lookup, sending decisions once and in order, and checking them against the core's record. Tested on a fake core only.
- The OCR reader copes with many more bill and summary layouts, tested on made-up claims.
- Field and bill line extraction from OCR and an LLM, compared and settled with evidence for each value. The LLM client refuses models that can run outside India.
- Fixed: a misread year in an admission date could raise a false age mismatch.
- Local page reading: PDF and photo rendering, OCR with word positions, page sorting.
- Database schema, job queue with leases and retries, append-only audit log, worker heartbeat in `/readyz`.
- Fraud signals: duplicate bills, impossible dates, total mismatch, name or age mismatch.
- Member records from the sandbox core. Gold stays 20/20 with real policy start dates.
- Rules engine, ruleset 2026.1: the three original policy wordings as data, with a clause and reason on every line. Gold 20/20.
- Project skeleton: API, worker, Postgres, web shell, Compose, CI.
- Project specification, rules reference (20/20 on gold), claim fixtures, policy fetch script.
