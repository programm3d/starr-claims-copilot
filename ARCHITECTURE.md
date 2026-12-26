# Architecture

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

Everything above is built and runs on the live site.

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
- Sarvam trains on inputs unless the account owner switches it off, and keeps them for 30 days unless retention is set to 0 days. Do both before the first claim.
- The live site uses Sarvam since 26 Dec 2026, for synthetic claims only.
- The code sends only to Sarvam's own address, only for models on a checked list, and does not follow redirects.

- For Bedrock, AWS says not to trust the ID prefix alone. At startup call `GetInferenceProfile` and refuse to start the LLM provider if any destination is outside `ap-south-1` and `ap-south-2`. Reject model IDs that do not start with `in.`.
- The `in.` profile is on the `bedrock-runtime` endpoint. The `bedrock-mantle` endpoint has no India region.
- An IAM policy that allows only the India profile backs this up.
- No third-party analytics, error tracking or fonts. Logs carry claim IDs, not names or document text.
- The sandbox core sits behind CloudFront, so we cannot vouch for where it runs. It holds synthetic data. In production Starr's core would be reached over a private link. Say this in the walkthrough.

If neither provider works: `LLM_PROVIDER=none` (OCR only). Google lists Gemini Flash models with processing in Mumbai, but its page says regional use outside the US and EU needs provisioned throughput, so it is not a quick swap.

## Calling the LLM

- Sarvam: plain HTTPS to `/v2/chat/completions` with a strict JSON schema. One retry when busy, none after a 40-second timeout. A request may be 10 MB at most, so five pages go in one call.
- Bedrock: `boto3`, client `bedrock-runtime` in `ap-south-1`, Converse API. This keeps the code independent of the model vendor. Check the AWS docs before writing calls.
- Ask for JSON that follows a schema, with `outputConfig.textFormat` in Converse. A new schema can take up to about 90 seconds on first use. Do not send `temperature` or `topP`; some models reject them.
- Check `stopReason` before reading content. Validate with Pydantic anyway.
- `LLM_EFFORT` sets how much a Bedrock model thinks. Sarvam models get the least thinking each allows. Compare settings and models in the evals.
- Record model ID, prompt version, tokens, latency and rupee cost on every call. Take prices from the provider's pricing page into config; do not hardcode from memory.

## Security

- The test hook must be open, so guard its downloads: `http`/`https` only, resolve the host and block private, loopback, link-local and metadata addresses (re-check on redirect), 25 MB per file, 40 files, 100 pages per claim, PDF/JPEG/PNG by content, 30 s timeout. The connection goes to the address that was checked, so a second DNS answer cannot lead elsewhere. Allow localhost only when `APP_ENV=test`.
- The workbench needs a login: accounts made with `python -m app.users`, which prints the password once; a signed `httpOnly`, `SameSite=Strict` cookie, `Secure` when the site is on HTTPS. Roles: officer, admin.
- Uploaded files are served only to signed-in users, with `nosniff`. Render page images, never the raw PDF.
- XML: escape every value going out; parse with `defusedxml`.
