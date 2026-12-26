# Discovery, architecture and rollout plan

For Starr Health. Figures marked † are proposals to agree with you, not measurements. Everything else was measured on synthetic claims by 26 Dec 2026.

## The problem

40,000 claims a month, 10 to 40 pages each, four days to decide. Most rules in the three policies are arithmetic: read a number, compare it with a limit, add up. Officers are needed for the claims where the papers are unclear or do not agree.

**What we built**: a copilot that reads the file, works out the payable amount with a policy clause for every deduction, flags problems, and hands an officer a decision to confirm.

**What it does not do**: pay without an officer, judge medical necessity, or replace the core.

## What we need to learn in week 0

We had the claims pack, the policies and the sandbox, but no interviews. These answers could change the plan:

| Question | Who | Why it matters |
|---|---|---|
| Where do the four days go: reading, queueing, or waiting for documents? | Claims head | Faster reading does not fix missing documents |
| What share of decisions is queried or overturned today? | Quality team | The baseline our error rate is compared with |
| When is a small deduction still an "approve"? | Senior officers | The policies do not say. We inferred 5% from your 20 checked claims |
| Which hospitals are in the network? | Network team | Needed for the 15% co-pay from 1 Jan 2027. Today an officer sets it once per hospital |
| How many calls may we make to the core at once, and is there a test environment? | IT | Replies take 2 to 6 seconds, and a decision cannot be undone |
| Retention, consent and audit rules | Compliance | Shapes storage and logs |

## Architecture

See [ARCHITECTURE.md](../ARCHITECTURE.md). In short: files are queued and read twice, by OCR and by an LLM. The two readings are compared. Rules in plain code work out the amount, fraud checks run, an officer decides, and the decision goes to the SOAP core exactly once. Every step is logged.

**The LLM never decides money.** It copies what is printed on a page, and explains the result once it is fixed. Where the two readings disagree and nothing on the documents settles it, an officer looks.

### Capacity

40,000 claims a month is about 1,800 per working day, or 4 a minute over 8 hours.

| | Measured | What that means at full volume |
|---|---|---|
| Reading | 20 claims (92 files) in about 185 s on the live 2-CPU server, OCR alone: 2 s a file | At 25 pages a claim†, about 45,000 pages a day. Plan for 8 CPUs of workers and test with real files first |
| LLM | ₹0.14 to read a claim of 5 pages, so about ₹0.03 a page, and ₹0.05 to explain the result | About ₹0.80 a claim, or ₹32,000 a month |
| Core | 2 to 6 s a call, at least 3 calls a claim | On average less than one call at a time. Peaks and retries need more, so agree a limit with IT |

Workers can be added without a change to the code, because the queue hands each job to one worker only. We have not tested more than 20 claims at once.

## Data residency and privacy

| Data | Where it is |
|---|---|
| Server, database, files, backups | AWS Mumbai |
| OCR | On that server. Pages do not leave it |
| LLM | Sarvam AI, which says its processing is in India. **We have asked for this in writing and do not have it yet** |

- **Before any real claim is used**, one of these must be true: a contract with Sarvam that covers India-only processing and retention, access to Amazon Bedrock with its India profile (built, but our account is not approved yet), or the LLM switched off.
- With the LLM off, no page leaves the server. More claims then go to an officer.
- On-prem: the same script installs everything on your own server.
- Encrypted in transit and on disk. Accounts for each officer, and every view of a claim is logged. Logs hold claim numbers, not names or document text.
- Health data is sensitive. Compliance should confirm the duties under the DPDP Act and IRDAI rules. We have not had a legal review.

## What the tests say

| | 20 claims you checked | 48 made-up claims in 6 unfamiliar layouts |
|---|---|---|
| Right decision | 20 of 20 | 31 of 48 |
| Wrong decision that no officer would see | 0 | 0 |
| Clean claims sent to an officer | 0 | 17 of 24 |
| Fraud caught | 2 of 2 | 20 of 24, and the other 4 went to an officer |

The first column flatters us, because the copilot was built with those claims. The second is the honest one: OCR alone, scored once before we changed anything for it. **Expect many claims to go to officers in the first weeks**, and fewer as each hospital's layout becomes known. In a later test on the same 48 claims, the LLM cut the clean claims sent to an officer, from 24 to 17 with an older reader and from 8 to 5 with today's.

## Pilot: 5 officers, 4 weeks†

| Week | What happens | To move on |
|---|---|---|
| 0 | Access, security review, residency settled, 5 officers trained (3 experienced, 2 newer), baseline measured | Baseline and residency signed off |
| 1 | Shadow: officers work as usual, the copilot runs silently, we compare every claim | Amount exact on 95%† of the claims it did not send to an officer; no known fraud missed |
| 2 | Assisted: officers see the recommendation and confirm each claim | Override rate under 15%†; no wrong payment traced to the copilot |
| 3 | Assisted, full caseload for the 5 | Median handling time down 40%† |
| 4 | Review, fix, decide | Go or no-go with the claims head |

Each week we read every override with the officers. A repeated reason becomes a rule or a layout fix, with a test, and the evals run again before it goes live.

**After the pilot**: 25 officers for a month, then everyone, one claim type at a time. Automatic approval of small clean claims is a separate decision for you, based on pilot data.

**Fallback**: officers can return to the old process at any time, since the core is unchanged. Stop the pilot on any wrong payment above ₹10,000† or any claim data leaving India.

## Success metrics

| Metric | Today | Pilot target† |
|---|---|---|
| Median turnaround | 4 days | Under 1 day for complete files |
| Officer minutes per claim | Measure in week 0 | Down 40% |
| Amount exact, against a senior officer's review | Measure in week 0 | 95% or better |
| Clean claims sent to an officer for a closer look | Not applicable | Under 30% by week 4 |
| Fraud flags that prove right | Measure in week 0 | 80% or better |
| LLM cost per claim | Not applicable | Under ₹2 |

The workbench already shows turnaround, step times, cost, overrides and what became of flagged claims.

## Risks

| Risk | What we do |
|---|---|
| A misread amount leads to a wrong payment | Two readings, arithmetic checks, the value shown on the scan, officer approval |
| Real documents are messier than the samples | Shadow week first. Unsure goes to an officer |
| Too many claims go to officers, and they lose patience | Start with the 10 hospitals that send most claims†; track the share weekly |
| Officers accept without looking | A reason is needed on flagged claims; weekly blind re-check of a sample |
| False fraud accusations | A flag means "check this" and never rejects a claim. Unclear readings do not raise flags |
| The core is slow or down | Retries. Claims and decisions wait safely |
| A decision is sent twice | One fixed request number per decision, saved before sending, then checked against the core |
| The sending step differs on the real core | Only login and member lookup have been tried on the real sandbox; sending was tested against a copy we wrote. Try it with IT in week 0 |
| Policy rules change | Each version of the rules applies by admission date, so old claims keep their result |
| Text on a page tries to steer the LLM | The LLM cannot set an amount or a decision |
| The LLM is down or slow | OCR carries on alone, and the claim says so |
| The one server fails | Daily database dumps on the same disk today. Before the pilot: disk snapshots, and a second server on standby |
| Scope changes during the pilot | One owner on your side, a change log, evals before and after. We did this once: the 2027 rules went live the evening we read the request |
