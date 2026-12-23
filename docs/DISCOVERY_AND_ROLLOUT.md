# Discovery, architecture and rollout plan

Draft for M1. Figures marked † are proposals to agree with Starr Health, not measurements.

## The problem

40,000 claims a month, 10 to 40 pages each, four days to decide. Officers spend most of that reading and copying numbers, then apply rules that are mostly arithmetic. Judgement matters on a minority of claims.

**What we build**: a copilot that reads the file, works out the payable amount with a clause for every line, flags problems, and hands an officer a decision to confirm.

**What we do not build now**: payment without an officer, medical-necessity review, replacement of the core.

## What we need to learn in week one

| Question | Who | Why |
|---|---|---|
| Where do the four days go: reading, queueing, or waiting for documents? | Claims head | Faster reading does not fix missing documents |
| What share is queried or overturned today? | Quality team | Baseline for our error rate |
| How are borderline deductions treated? | Senior officers | The policy text does not settle everything |
| What limits does the core have, and is there a test environment? | IT | Slow responses and short sessions cap throughput |
| Retention, consent, audit rules | Compliance | Shapes storage and logs |

## Architecture

See [ARCHITECTURE.md](../ARCHITECTURE.md). In short: queued ingestion, two independent readings of each page, a rules engine with no AI in it, fraud checks, an officer's approval, then an idempotent push to SOAP. Everything is logged.

**Capacity.** 40,000 a month is about 1,800 per working day, or 3 to 4 a minute over an 8-hour day. The core is the tight spot: each claim needs at least one lookup, one submission and one status check, at 2 to 6 seconds each and 25 calls per session. That needs several sessions in parallel, so agree a limit with Starr's IT.

## Data residency and privacy

- Compute, storage, backups and logs in AWS Mumbai. Model processing only in Mumbai and Hyderabad, checked at startup and limited by IAM.
- On-prem option: the same Compose files, with OCR only and no external model. Expect more claims sent to officers.
- Encrypted in transit and at rest. Access by role. Reads of claim files are logged.
- Health data is sensitive: compliance should confirm obligations under the DPDP Act and IRDAI rules before real data is used. We have not had legal review.

## Pilot: 5 officers, 4 weeks†

| Week | What happens | To move on |
|---|---|---|
| 0 | Access, security review, train 5 officers (3 experienced, 2 newer), measure the baseline | Baseline signed off |
| 1 | Shadow: officers work as usual, the copilot runs silently, we compare | Payable exact on 95%†, no missed fraud among known cases |
| 2 | Assisted: officers see recommendations. Every claim is confirmed by hand | Override rate under 15%†, no wrong payment traced to the copilot |
| 3 | Assisted, full caseload for the 5 | Median handling time down 40%† |
| 4 | Review, fix, decide | Go or no-go with the claims head |

Then 25 officers, then everyone, one claim type at a time. Automatic approval of small clean claims is a separate decision for later, based on pilot data.

**Fallback**: officers can go back to the old process at any time. The copilot never blocks the core. Stop the pilot on any wrong payment above ₹10,000† or any data leaving India.

## Success metrics

| Metric | Today | Pilot target† |
|---|---|---|
| Median turnaround | 4 days | Under 1 day for complete files |
| Officer minutes per claim | Measure in week 0 | Down 40% |
| Payable amount exact, against senior review | Measure | 95% or better |
| Fraud flags that prove right | Measure | 80% or better |
| Cost per claim | Measure | Agree after live evals |

## Risks

| Risk | What we do |
|---|---|
| Misread amount leads to a wrong payment | Two readings, arithmetic checks, highlights, officer approval |
| Officers accept without looking | Reason needed on flagged claims; weekly blind re-check of a sample |
| False fraud accusations | Flags mean "check this", never an automatic denial; precision tracked |
| Core is slow or down | Outbox, retries, one request ID per decision; claims wait safely |
| Decision sent twice | Fixed `RequestId`, saved before sending, then reconciled |
| Real documents are messier than the samples | Shadow week; unsure goes to an officer |
| Policy wording changes | Versioned rules with effective dates |
| Text in a document tries to steer the model | Model output cannot set amounts or decisions; tested |
| Model or region unavailable | OCR-only mode |
| Scope changes mid-pilot | Change log, evals before and after, one owner at Starr |
