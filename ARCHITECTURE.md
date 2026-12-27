# Architecture

How the claims copilot is built and why, and how we would roll it out at Starr Health. Setup and results are in the [README](README.md).

- **Design**: [flow](#flow), [stack](#stack), [trade-offs](#trade-offs), [repo layout](#repo-layout), [data model](#data-model), [failure handling](#failure-handling)
- **How it decides**: [reading a claim](#reading-a-claim), [payable amount](#payable-amount), [fraud checks](#fraud-checks)
- **Around it**: [test hook](#test-hook), [core adapter](#core-adapter), [data residency](#data-residency), [calling the LLM](#calling-the-llm), [security](#security)
- **[Discovery and rollout plan](#discovery-and-rollout-plan)**: questions for week 0, capacity, pilot with 5 officers, metrics, risks
- **[Main decisions and assumptions](#main-decisions-and-assumptions)**

## Flow

```mermaid
flowchart LR
  U[Officer upload] --> API
  G[Grader: /api/eval/claims] --> API
  API[FastAPI] --> DB[(Postgres: data, queue, audit)]
  API --> FS[(File store)]
  DB --> W[Worker]
  W --> X[Extract: OCR + LLM]
  X --> F[Fraud signals]
  F --> R[Rules engine]
  R --> DB
  X -.-> B[LLM processed in India]
  W --> C[Core adapter]
  C <--> S[SOAP core]
  DB --> UI[Officer workbench]
  UI -->|approve or override| DB
```

One claim moves through named steps: `download → classify → extract → policy_lookup → decide → ready`. `decide` runs the fraud checks and the rules in one transaction. If an earlier claim with the same bill is read late, `recheck` decides the later one again. After an officer decides: `submit → reconcile`. Every step is a retryable job that stores its result, duration and cost, which gives progress and per-step latency for free.

## Stack

| Concern | Choice | Why |
|---|---|---|
| API and worker | Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic 2 | One language for OCR, rules, evals |
| Database and queue | Postgres 16, jobs table with `FOR UPDATE SKIP LOCKED` | One stateful service; job, data and audit commit together |
| Files | Local volume behind a small `Storage` interface | On-prem ready; S3 Mumbai can be added later |
| OCR | RapidOCR, inside the container. The worker needs about 0.5 GB of memory | Word boxes for highlights; works offline |
| LLM | A vision-capable model on Sarvam AI, or on Amazon Bedrock through an India profile. Set by `LLM_PROVIDER` and `LLM_MODEL` | Vision and structured output, processed in India. Two providers, so neither one can stop us |
| UI | React, Vite, TypeScript | Static build |
| Deploy | Docker Compose with Caddy for TLS, one VM in Mumbai | The same Compose file is the on-prem bonus |

Not used, on purpose: Kubernetes, Kafka, Redis, a vector database, an agent framework. The three policies are short, so their clauses are a file in the code.

## Trade-offs

| We chose | Instead of | What it costs us |
|---|---|---|
| Rules in code, LLM only reads and explains | Letting the LLM adjudicate | Every new rule needs a code or config change and a test |
| Two readings of each page, OCR and LLM | One reading | More compute and time per claim |
| Uncertain claims go to an officer | A best guess | Fewer claims are decided automatically |
| Postgres as the queue | A message broker | Would need revisiting well above 40,000 claims a month |
| One VM | A cluster | No automatic failover; recovery is a restore from backup |

Everything above is built. The live site runs it with Sarvam AI; Bedrock is built but our account is not approved yet.

## Repo layout

```
backend/app/
  api/            routes: eval hook, sessions, claims, decisions (with audit and metrics)
  workbench.py    what the officer's screens show
  reports.py      audit trail, overrides, metrics
  users.py        accounts, passwords, session cookies
  domain/         pure models: Claim, Bill, LineItem, Finding, Adjudication
  extraction/     files, ocr, classify, labels (from OCR), vision (from the LLM), parse, items (suggested types), reconcile, prompts/
  explain/        a finished result in plain words, with checked quotes
  rules/          engine.py, one rules file per version, clauses.yaml     (no I/O)
  fraud/          signals.py                              (no I/O)
  core_adapter/   soap, client (session, retries), faults, policies, outbox, reconcile
  llm/            interface, choice of provider, Sarvam client, Bedrock client, India checks
  jobs/           queue, worker, steps
  audit/
  db/             models, migrations
backend/tests/    unit, contract, integration, pack, fake_core/
frontend/
backend/tools/    evals, made-up claims, drawing test pages
evals/            hand-worked cases, reports/
compose.yaml      local stack
deploy/           Caddyfile, compose.prod.yaml, setup.sh, backup.sh
```

`rules/` and `fraud/` import only `domain/`. A test enforces this.

## Data model

Defined in `backend/app/db/models.py`. Everything read from documents belongs to a **run**, because the same claim can be sent again with other files.

| Table | Key columns |
|---|---|
| `users` | id, username (unique), display_name, role (`officer`, `admin`), password_hash |
| `claims` | id, external_id (unique), policy_number, claim_type, source (`upload`, `eval`, `seed`), network, network_source (`request`, `hospital`, `officer`), status, received_at, ready_at, decided_at, assigned_to, version |
| `runs` | id, claim_id, number (highest is current), request_hash, file_urls, status, step, error, problems (json: bad files, services down), facts (json: what the documents say), policy (json: as used, and its source), ready_at |
| `documents` | id, run_id, position, sha256, storage_key, original_name, mime |
| `pages` | id, document_id, page_no, doc_type, width, height, image_key, ocr_words (json), quarter_turns, tilt |
| `fields` | id, run_id, name, value, raw_text, page_id, bbox, confidence, method, chosen (one per name) |
| `line_items` | id, run_id, position, page_id, bbox, description, category, amount, confidence |
| `policies` | policy_number, plan, member_name, age, date_of_birth, sum_insured, first_start_date, fetched_at |
| `findings` | id, run_id, code, severity (`flag`, `info`), message, evidence (json) |
| `adjudications` | id, run_id, ruleset_version, decision, billed, payable, clauses, trace (json: claim type, reason, lines, adjustments, issues), created_at |
| `explanations` | id, adjudication_id (unique), summary, clauses (json: meaning and quote for each), created_at |
| `decisions` | id, claim_id, version, adjudication_id, officer_id, action, decision, payable, reason, line_changes (json), created_at |
| `core_submissions` | id, decision_id, request_id (unique), state, attempts, reference_number, last_error |
| `jobs` | id, claim_id, run_id, step, payload, dedupe_key, state, attempts, run_after, lease, locked_until, last_error, duration_ms, cost_inr |
| `hospitals` | key (name and place on the bill), name, network, set_by, set_at |
| `worker_heartbeats` | name, last_seen |
| `audit_events` | id, at, actor, claim_id, action, before, after, ruleset_version, model_id, prompt_version |
| `bill_index` | bill_no, claim_id, policy_number, admitted, discharged, line_total, received_at |

`audit_events` is append-only: triggers block update, delete and truncate. The database owner could still remove the triggers, so in production the app should connect as a role that does not own the table. An override is kept with the officer's decision, changed lines included. The recommendation is never edited or replaced by it.

## Failure handling

- A job that raises is retried with backoff (3 tries for the claim steps, 5 for the core), then the claim gets a finding and becomes `query`, or `failed` only if there is nothing to read.
- A worker holds a job through a 30-second lease that it keeps renewing. If it crashes, the job is picked up again when the lease ends. If it was only slow, its old lease is refused and its results are dropped. Steps must be safe to run twice.
- LLM down: carry on with OCR only. If required fields are missing, the decision is `query`.
- Explanations are written after the claim is ready, when no other work waits. If that fails twice, the reasons from the rules are still there.
- Core down: keep retrying the lookup for 90 s. Then use an older copy of the member record, or else the ID card for plan and sum insured, add the issue `policy_unverified`, and return `query`. With only the ID card, waiting periods cannot be checked.

## Reading a claim

1. Files are stored by their SHA-256. The type is taken from the bytes, not the name.
2. Each page becomes an image. Turned and tilted pages are straightened, and boxes are mapped back to the original.
3. OCR gives words with positions. Keywords sort the page: bill, discharge summary, prescription, ID card or other (such as a lab report).
4. The LLM sees the page **images**, not the OCR text, so the two readings are independent. Both fill in the same form with the text as printed.
5. The two readings are compared, and each value keeps its page, box and printed text.

| Situation | What happens |
|---|---|
| Both agree | High confidence |
| Bill amounts differ, and exactly one mix of the values read adds up to a total that was read | Taken, medium confidence |
| A name, date or policy number differs, and only one reading is also printed on another page | Taken, medium confidence |
| Only one reader found it | Medium confidence, or low if the page was hard to read |
| They differ and nothing settles it | OCR reads a smoothed copy once more. Still no agreement: low |
| OCR reads its own value twice | The LLM cannot overrule it. An officer looks |
| A required value is missing or low | `query` with the reason |

**Arithmetic may choose between two readings, but never invents a value or changes a clear one.** Otherwise it would erase the tampering we look for.

A bill item is looked up by name, then by its words. If neither settles it, the LLM may suggest a type, and the claim always goes to an officer.

## Payable amount

One file of limits for each version of the rules, in `backend/app/rules/data/`, chosen by **admission date**: 2026.1, or 2027.1 from 1 Jan 2027. A version that has decided claims is never edited.

| | Smart Health | Family Floater | Senior Care | Clause |
|---|---|---|---|---|
| Normal room, per day | 1% of sum insured | ₹6,000 | ₹5,000 | 4.1 |
| ICU, per day | 2% of sum insured | ₹12,000 | ₹10,000 | 4.1 |
| Cataract, per eye | ₹40,000 | ₹35,000 | ₹30,000 | 4.3 |
| Co-pay | 10% from age 61 | none | 20% | 6.1 |
| Co-pay outside the network, from 2027 | 15% | 15% | 15% | 1.2 |
| Most co-pay in total, from 2027 | 30% | 30% | 30% | |

1. Billed is the sum of the lines, not the printed total.
2. Waiting periods: 24 months for listed treatments (3.2), 30 days for the rest except accidents (3.1). Inside one, the claim is rejected.
3. The eight non-payable items pay 0 (5.1).
4. A room above the limit cuts room rent, nursing, doctor visits, surgeon, anaesthetist and OT charges by `limit / rate` (4.1, 4.2). Each line is rounded, half up. Not for day care from 2027.
5. Cataract limit (4.3), then co-pay (6.1, 1.2), then sum insured (1.3).

Example, CLM010 (Family Floater, room at ₹10,800 a day, limit ₹6,000, so 55.56%):

| Line | Billed | Payable |
|---|---|---|
| Room rent | 43,200 | 24,000 |
| Nursing | 3,200 | 1,778 |
| Doctor visits | 4,800 | 2,667 |
| Pharmacy, diagnostics, consumables | 15,700 | 15,700 |
| Three non-payable items | 1,200 | 0 |
| **Total** | **68,100** | **44,145** |

**Decision**: a fraud flag or missing evidence gives `query`, with the amount still worked out. Otherwise 0 is `reject`, 95% of the bill or more is `approve`, and anything else is `partial`.

**Explanations.** Every line has a reason from a template. With an LLM, a later step adds a summary and the meaning of each cited clause. It gets no name, claim number, policy number or diagnosis. Code drops a quote that is not word for word in that clause, a figure that is not in the result, and a summary that states a decision. It cannot check that the wording itself is right, so the screen says that AI wrote it.

`reference/rules_reference.py` is a second, independent version of these rules. Tests compare the two on all 60 claims.

## Fraud checks

Any flag makes the claim a `query`. It never rejects one.

| Flag | Rule | Not flagged |
|---|---|---|
| `duplicate_bill` | The bill number was used by a different claim that arrived earlier | The same page twice in one claim, or the same claim sent again. Only the later claim is flagged |
| `impossible_dates` | Discharge before admission | |
| `total_mismatch` | The lines do not add up to the printed total before discount and tax | A doubtful amount: it is read again, then goes to an officer without a flag |
| `name_age_mismatch` | Another patient name, or ages more than 1 year apart, between bill, summary and ID card | Initials, word order, a missing middle name, titles, handwriting |

A value that may be misread never raises a flag, because a false accusation is worse than a second look. The bills of the claims pack count as already used.

## Test hook

`POST /api/eval/claims`, switched on with `EVAL_HOOK_ENABLED=true`. No login, as the brief asks.

```json
{"claim_id": "CLM010", "policy_number": "STH2402960", "files": ["https://.../a.pdf"], "network": true}
```

It answers at once with `{"status_url": "https://host/api/eval/claims/<run>/status"}`. That address gives:

```json
{
  "status": "ready",
  "result": {
    "decision": "partial", "payable_amount": 44145, "claim_type": "inpatient",
    "fields": {"patient_name": "Anita Das", "admission_date": "2026-10-14", "discharge_date": "2026-10-18",
               "diagnosis": "Typhoid fever", "total_billed": 68100},
    "fraud_flags": []
  }
}
```

- `status` is `queued`, `processing`, `ready` or `failed`. `failed` is only for claims with no readable file. `result` is `null` until `ready`.
- `result` also has `policy_clauses`, and `lines` with a reason for each. A field that could not be read is `null`.
- The same request again gives the same address. The same claim number with other files starts a new run.
- `409` for the number of a claim that an officer uploaded: this address needs no login, so it cannot change those. `413` for a request above 1 MB.
- For impossible dates, `discharge_date` is admission plus room days, as in the gold claims.

The workbench API is described at `/api/docs`.

## Core adapter

SOAP 1.1 at `/core`. The brief says `/`, which returns 404.

- **Sessions**: one per worker, shared by its threads, renewed at 4 minutes or 22 calls, before the core's limits of 5 minutes or 25 calls. If it still expires, the adapter logs in again and repeats the call.
- **Retries**: the core sends every fault as an HTTP error with a body, so the error code decides. A busy core or a timeout is retried up to 8 times with growing pauses. A wrong request is not.
- **One submission per decision**: the decision and its `RequestId` are saved together before the first call, and every retry uses the same `RequestId`. A newer decision waits while an older one is being sent.
- **Reconciling**: the adapter asks the core for the status and compares reference and amount, again every 10 minutes until confirmed. A difference is shown to people, never fixed by itself.

## Data residency

| Data | Where |
|---|---|
| VM, database, files, backups, logs | AWS Mumbai (`ap-south-1`) |
| LLM processing, Sarvam | Sarvam's trust page says production and inference are in India. See the limits below |
| LLM processing, Bedrock | The `in.` inference profile in `LLM_MODEL`, called from `ap-south-1`. AWS lists only Mumbai and Hyderabad as destinations |
| OCR | Inside our container, with the runtime's usage reporting switched off |
| Core | Starr's own endpoint |

Bedrock was checked on 23 Dec 2026 against the AWS model card, Sarvam on 24 Dec 2026 against its trust page, privacy policy and API docs.

- **Sarvam's word is all we have.** Its API has no way to ask where a request runs, and its privacy policy allows some transfers abroad for its own accounts. Only synthetic claims may go there until Sarvam confirms India-only processing in writing. A real rollout needs that contract, or Bedrock.
- Sarvam trains on inputs unless the account owner switches it off, and keeps them for 30 days unless a shorter time is set.
- The live site uses Sarvam since 26 Dec 2026, for synthetic claims only.
- The code sends only to Sarvam's own address, only for models on a checked list, and does not follow redirects.
- For Bedrock, AWS says not to trust the ID prefix alone. So the code asks AWS where the profile can send requests, and refuses it if any destination is outside Mumbai and Hyderabad.
- The `in.` profile is on the `bedrock-runtime` endpoint. The `bedrock-mantle` endpoint has no India region.
- An IAM policy that allows only the India profile backs this up.
- No third-party analytics, error tracking or fonts. Logs carry claim IDs, not names or document text.
- The sandbox core sits behind CloudFront, so we cannot vouch for where it runs. It holds synthetic data. In production Starr's core would be reached over a private link.

If neither provider works: `LLM_PROVIDER=none` (OCR only). Google lists Gemini Flash models with processing in Mumbai, but its page says regional use outside the US and EU needs provisioned throughput, so it is not a quick swap.

## Calling the LLM

- Sarvam: plain HTTPS to `/v2/chat/completions` with a strict JSON schema. One retry when busy, none after a 40-second timeout. A request may be 10 MB at most, so five pages go in one call.
- Bedrock: `boto3`, client `bedrock-runtime` in `ap-south-1`, Converse API. This keeps the code independent of the model vendor.
- Replies must follow a JSON schema and are checked with Pydantic as well.
- Text on a page is data. The prompts say to ignore instructions in it, and nothing the LLM returns can set an amount or a decision.
- `LLM_EFFORT` sets how much a Bedrock model thinks. Sarvam models get the least thinking each allows.
- Model, prompt version, time and rupee cost are kept for every step that calls it. Prices are settings.

## Security

- The test hook must be open, so guard its downloads: `http`/`https` only, resolve the host and block private, loopback, link-local and metadata addresses (re-check on redirect), 25 MB per file, 40 files, 100 pages per claim, PDF/JPEG/PNG by content, 30 s for a file and 4 minutes for all files of a claim, also when a server sends one byte at a time. The connection goes to the address that was checked, so a second DNS answer cannot lead elsewhere. Allow localhost only when `APP_ENV=test`.
- The workbench needs a login: accounts made with `python -m app.users`, which prints the password once; a signed `httpOnly`, `SameSite=Strict` cookie, `Secure` when the site is on HTTPS. Roles: officer, admin.
- Wrong passwords: 20 in 5 minutes from one address, then that address waits. Counted by address, because counting by name would let anyone lock an officer out. At most 4 passwords are checked at once, since each check takes 16 MB.
- A request above 1 MB is refused before it is read. Uploads may be larger, but the login is checked first.
- Any error while opening a file means "damaged", and very narrow or tiny images are refused. One bad page does not lose the other pages of a claim.
- Pages are loaded one at a time, so long claims do not fill the memory. Downloads have their own threads, so slow file servers do not hold up claims that are being read.
- No new files are kept when less than 1 GB of disk is free, because the database is on the same disk.
- Uploaded files are served only to signed-in users, with `nosniff`. Render page images, never the raw PDF.
- XML: escape every value going out; parse with `defusedxml`.

## Discovery and rollout plan

For Starr Health. Figures marked † are proposals to agree with you, not measurements. Everything else was measured on synthetic claims by 26 Dec 2026.

### The problem at Starr Health

40,000 claims a month, 10 to 40 pages each, four days to decide. Most rules in the three policies are arithmetic: read a number, compare it with a limit, add up. Officers are needed for the claims where the papers are unclear or do not agree.

**What we built**: a copilot that reads the file, works out the payable amount with a policy clause for every deduction, flags problems, and hands an officer a decision to confirm.

**What it does not do**: pay without an officer, judge medical necessity, or replace the core.

### What we need to learn in week 0

We had the claims pack, the policies and the sandbox, but no interviews. These answers could change the plan:

| Question | Who | Why it matters |
|---|---|---|
| Where do the four days go: reading, queueing, or waiting for documents? | Claims head | Faster reading does not fix missing documents |
| What share of decisions is queried or overturned today? | Quality team | The baseline our error rate is compared with |
| When is a small deduction still an "approve"? | Senior officers | The policies do not say. We inferred 5% from your 20 checked claims |
| Which hospitals are in the network? | Network team | Needed for the 15% co-pay from 1 Jan 2027. Today an officer sets it once per hospital |
| How many calls may we make to the core at once, and is there a test environment? | IT | Replies take 2 to 6 seconds, and a decision cannot be undone |
| Retention, consent and audit rules | Compliance | Shapes storage and logs |

### Capacity

40,000 claims a month is about 1,800 per working day, or 4 a minute over 8 hours.

| | Measured | What that means at full volume |
|---|---|---|
| Reading | 20 claims (92 files) in about 185 s on the live 2-CPU server, OCR alone: 2 s a file | At 25 pages a claim†, about 45,000 pages a day. Plan for 8 CPUs of workers and test with real files first |
| LLM | ₹0.14 to read a claim of 5 pages, so about ₹0.03 a page, and ₹0.05 to explain the result | About ₹0.80 a claim, or ₹32,000 a month |
| Core | 2 to 6 s a call, at least 3 calls a claim | On average less than one call at a time. Peaks and retries need more, so agree a limit with IT |

Workers can be added without a change to the code, because the queue hands each job to one worker only. We have not tested more than 20 claims at once.

### Privacy before real claims

Where each kind of data is kept is [above](#data-residency).

- **Before any real claim is used**, one of these must be true: a contract with Sarvam that covers India-only processing and retention, access to Amazon Bedrock with its India profile (built, but our account is not approved yet), or the LLM switched off.
- With the LLM off, no page leaves the server. More claims then go to an officer.
- On-prem: the same script installs everything on your own server.
- Encrypted in transit and on disk. Accounts for each officer, and every view of a claim is logged. Logs hold claim numbers, not names or document text.
- Health data is sensitive. Compliance should confirm the duties under the DPDP Act and IRDAI rules. We have not had a legal review.

### What the tests say

| | 20 claims you checked | 48 made-up claims in 6 unfamiliar layouts |
|---|---|---|
| Right decision | 20 of 20 | 31 of 48 |
| Wrong decision that no officer would see | 0 | 0 |
| Clean claims sent to an officer | 0 | 17 of 24 |
| Fraud caught | 2 of 2 | 20 of 24, and the other 4 went to an officer |

The first column flatters us, because the copilot was built with those claims. The second is the honest one: OCR alone, scored once before we changed anything for it. **Expect many claims to go to officers in the first weeks**, and fewer as each hospital's layout becomes known. In a later test on the same 48 claims, the LLM cut the clean claims sent to an officer, from 24 to 17 with an older reader and from 8 to 5 with today's.

### Pilot: 5 officers, 4 weeks†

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

### Success metrics

| Metric | Today | Pilot target† |
|---|---|---|
| Median turnaround | 4 days | Under 1 day for complete files |
| Officer minutes per claim | Measure in week 0 | Down 40% |
| Amount exact, against a senior officer's review | Measure in week 0 | 95% or better |
| Clean claims sent to an officer for a closer look | Not applicable | Under 30% by week 4 |
| Fraud flags that prove right | Measure in week 0 | 80% or better |
| LLM cost per claim | Not applicable | Under ₹2 |

The workbench already shows turnaround, step times, cost, overrides and what became of flagged claims.

### Risks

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

## Main decisions and assumptions

| Decision | Why |
|---|---|
| The LLM reads and explains; code decides | The same claim must always pay the same, and an auditor must be able to follow why |
| Two independent readings of every page | A misread digit looks like fraud. Agreement is a measure of confidence we can defend |
| RapidOCR, not Tesseract | On all 286 pages it read more dates, totals and numbers exactly, and 58 of 60 handwritten names against 49 |
| Two LLM providers behind one setting | A new AWS account was refused every model. One provider must not be able to stop us |
| The core's record wins over the ID card | A card can be altered |
| Results belong to a run, not to a claim | The same claim can arrive again with other files, and old results must stay explainable |
| The claim that came first is finished first | With 20 claims at once, even the first took 165 s before |
| An override is saved with the decision and never replaces the recommendation | Both stay visible, and overrides show us what to fix |
| Pages reach our server directly, with no tunnel or CDN in front | Claim data would otherwise pass through servers abroad |

The policies and the brief leave some questions open. We assumed:

| Question | What we do |
|---|---|
| When does a small deduction become `partial`? | Below 95% of the bill. The gold claims fit any limit from about 91% to 98% |
| Amount for a claim inside a waiting period | 0, citing only 3.1 or 3.2. No gold claim is a `reject`, so this is unconfirmed |
| Does "within 30 days" include day 30? | No. Days 0 to 29 are excluded |
| Which age counts for co-pay? | The one in the core |
| Which clause covers the 15% co-pay? | 1.2, which defines a network hospital. The policies have no clause for the co-pay itself, and the reason says so |
| Which hospitals are in the network? | What came with the claim, or else what an officer last said about that hospital. If unknown, a 2027 claim is a `query` |
