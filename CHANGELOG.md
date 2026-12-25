# Changelog

Newest first. For rule changes give the ruleset version, effective date, who asked, and eval results before and after.

## Unreleased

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
