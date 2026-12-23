# Problem statement

Transcribed from the India AI Open portal (Round 2, Forward Deployed Engineer, Scale). If this differs from the portal, the portal wins.

**Starr Health Claims Copilot: deploy into an insurer in 5 days**

## Overview

Starr Health, a health insurer, processes 40,000 claims a month. Each claim means a claims officer reading 10 to 40 pages (hospital bills, discharge summary, prescriptions, lab reports, ID), applying policy rules (room rent capping, waiting periods, co-pay, non-payable items), spotting fraud and deciding. Turnaround is 4 days and the regulator wants it faster. Deploy a claims copilot into their environment. Their core system is a legacy SOAP service, data must stay in India, and the client will change the scope mid-week.

## Architecture expected

Document ingestion with OCR or a vision model (async, queued) → deterministic rules engine plus LLM clause reasoning with citations → fraud signals → officer workbench → SOAP core adapter → audit log and evals.

## What we are given

- 60 synthetic claim files: scanned PDFs and phone photos, some handwritten, some duplicated or tampered.
- 3 policy wordings (PDF), and a gold set of 20 claims with expected payable amount and decision.
- A hosted mock core system: SOAP/XML, 2 to 6 second responses, sessions that expire.
- Claims pack: <https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832538736-starr_claims_v1.zip>
- Core sandbox: <https://d1zpa9eaxy19y4.cloudfront.net> (login in `.env.example`). The brief says operations are at `/`; they are at `/core`.

## Test hook

Automated tests use `POST /api/eval/claims`. "Keep it exactly; enable it with an env flag on your deployment." Contract in [specs/API.md](specs/API.md). Hidden claims are sent one after another, including planted fraud.

Decisions: approve = pay in full, partial = pay less than billed, reject = nothing payable, query = send back to an officer.

The GitHub repo must be **public** and **created after the brief unlocked**.

## Mandatory

- **M1** Discovery, architecture and rollout plan: a pilot with 5 officers, success metrics, risks, data residency approach.
- **M2** Ingestion pipeline: multi-file upload, page classification (bill, discharge, prescription, ID, other), structured extraction (patient, admission and discharge dates, diagnosis, line items with amounts). Async with retries and progress.
- **M3** Adjudication: deterministic rules (proportional room-rent deduction, co-pay, sub-limits, waiting periods, non-payables) plus LLM interpretation of policy clauses with citations to the policy text. A payable amount with a reason on every line.
- **M4** Fraud and quality signals: duplicate bills across claims, impossible dates, totals that don't match their lines, name or age mismatches between documents.
- **M5** Officer workbench: a queue; a claim view where every extracted field links to its source page; approve or override with a reason (overrides are logged); turnaround metrics.
- **M6** Core integration: a SOAP adapter with session handling, retries and idempotency, pushing decisions and reconciling status.
- **M7** Change request (unlocks in the portal on 23 Dec, 10:00 AM): a new claim type and a new co-pay rule. Ship it with a changelog and updated evals.

## Good to have

- **G1** Reproducible evals: field-level F1, payable amount error, decision accuracy, ₹ cost per claim, latency per step.
- **G2** An audit trail of every automated and human decision.

## Bonus

Handwritten Hindi documents. An officer chat grounded on one claim's documents. A Docker Compose install for on-prem.

## Scoring

| Area | What they look for | Points | Tasks |
|---|---|---|---|
| Discovery, architecture, rollout | Realistic, risk-aware, residency covered | 8 | T16 |
| Extraction pipeline | Field accuracy on hidden claims, async robustness | 18 | T04, T05, T06 |
| Adjudication | Payable amount accuracy with correct citations | 20 | T03, T08 |
| Fraud signals | Catches the planted cases, few false alarms | 10 | T07 |
| Officer workbench | Source highlights, overrides, audit | 12 | T11, T12 |
| Core adapter | Sessions, retries, idempotency | 10 | T09 |
| Change request | Shipped in time, evals updated | 12 | T14 |
| Evals and engineering | Reproducible evals, docs, tests, deployment | 10 | T10, T13, T17 |
| Bonus | Any bonus feature, working live | +30 | T13, T15 |

The walkthrough will ask: which decisions you kept out of the LLM and why, how an officer can trust a number, and how you handled the change request. Keep notes in [DECISIONS.md](DECISIONS.md).
