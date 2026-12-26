# Tasks

Status: `todo`, `doing (who)`, `done`, `blocked (why)`. One agent per task. Stay in the paths a task owns; if you must touch others, say so in your note.

## Order

```mermaid
flowchart LR
  T00[T00 Human setup] --> T09
  T01[T01 Skeleton] --> T02[T02 Schema, queue]
  T01 --> T03[T03 Rules]
  T01 --> T04[T04 Render, OCR]
  T02 --> T05[T05 LLM extraction]
  T04 --> T05
  T05 --> T06[T06 Pipeline, test hook]
  T03 --> T06
  T01 --> T07[T07 Fraud]
  T07 --> T06
  T03 --> T08[T08 Explanations]
  T02 --> T09[T09 Core adapter]
  T09 --> T06
  T06 --> T10[T10 Evals]
  T02 --> T11[T11 Workbench]
  T11 --> T12[T12 Decisions, audit, metrics]
  T09 --> T12
  T06 --> T13[T13 Deploy]
  T03 --> T14[T14 Change request]
  T12 --> T15[T15 Bonus]
  T13 --> T17[T17 Docs, demo, submit]
```

After T01, these can run at the same time: T02, T03, T04, T07.

## Schedule

| Day | Goal |
|---|---|
| Wed 23 | T00, T01, T02, T03, T07. Read the change request and write its spec |
| Thu 24 | T04, T05, T06, T09. **First deployment with the test hook working, even if rough** |
| Fri 25 | T08, T10, T11, T14 |
| Sat 26 | T12, T13 hardening, T15 (chat), T16 |
| Sun 27 | Fix what evals show, T17. Freeze by 18:00, submit by 20:00 |

If time runs short, cut in this order: Hindi, chat polish, metrics charts, LLM summaries (templates still give a reason and clause on every line). Never cut the test hook, rules, change request, audit or deployment.

---

### T00 Human setup
Status: todo. Only the human can do these.
- [x] Policy fetch, 23 Dec. Gold is still 20/20 with real start dates. Nine claims become `reject`, all clause 3.2: CLM029, 030, 037, 038, 040, 045, 051, 055, 059.
- [x] Paste the change request from the portal into `docs/CHANGE_REQUEST.md`.
- [ ] Sarvam AI: training switched off, retention 0 days, key in `.env`, then run `python -m app.llm.check`.
- [ ] AWS account with Bedrock access (blocked by AWS on 24 Dec; now only the alternative).
- [x] A VM in Mumbai and a domain name.
- [x] A new **public** GitHub repo.
- [ ] Answer the open questions in `docs/DECISIONS.md` if the organisers reply.

### T01 Skeleton
Status: done. CI passes on GitHub. A clean checkout with no `.env` reaches a green `/healthz` and `/readyz`; lint, types and 21 tests pass; `/readyz` gives 503 while the database is down and recovers. Owns: repo root, `backend/`, `frontend/` scaffolding, `deploy/`, CI.
Compose with `api`, `worker`, `db`, `web`; `Makefile` (`up`, `test`, `lint`, `eval`); settings from env; CI running lint, tests and the rules check.
**Done when** a clean checkout reaches a green `/healthz` with `make up`, and CI passes. On Windows, give the plain `docker compose` equivalents too.

### T02 Schema, queue, audit
Status: done. Tested on real Postgres: a killed worker's job is finished by another, 8 threads never run a job twice, a slow worker cannot write after losing its job, and audit rows refuse update, delete and truncate.
How to add a step: add a `Step` to `build_steps` in `app/jobs/steps.py`. `run` does the slow work and returns `Done(save)`; only `save` writes, in the transaction that ends the job, and it also enqueues the next step (use `dedupe_key`). Raise `PermanentError` to skip retries. Tests that need the database use the `engine` fixture. New migration: change `app/db/models.py`, then `alembic revision --autogenerate`.
Needs T01. Owns: `db/`, `jobs/`, `audit/`.
Tables from ARCHITECTURE, job queue with leases, backoff and step timing, append-only audit.
**Done when** tests show a killed worker's job is retried, two workers never run the same job, and updating an audit row fails.

### T03 Rules engine
Status: done. Equals the reference on all 60 fixtures at 10 policy ages each (600 cases); every listed edge case has a test; the trace is checked to add up in every engine test, including 300 random claims. Use `app.rules.engine.adjudicate`. Name matching is exact only; fuzzy and LLM mapping is T08. Needs T01. Owns: `rules/`, `domain/`.
Spec: ADJUDICATION. Plans in YAML, a trace with a reason per line, clause text split from the policy PDFs.
**Done when** it equals `reference/rules_reference.py` on all 60 fixtures, every edge case listed has a test, and the trace always adds up to the payable amount.

### T04 Rendering, OCR, classification
Status: done. All 286 pages sorted correctly. In the printed text, all 792 dates, IDs, totals and diagnoses, all 729 amounts and all 729 item names checked were read. Boxes checked by re-reading 561 of them on the original image. About 1 s per page on 2 cores, 0.8 s on 4, and 0.5 GB of memory in the worker.
How to use: `files.render(bytes)` gives pages (or raises `UnreadableFile`), `ocr.read(image)` gives words with boxes, `classify(page.text)` gives the type or `None`. Storing files and pages is left to T06. After changing any of these run `docker compose run --rm --no-deps tools pytest -m pack` (about 3 minutes, needs the claims pack).
Watch out in T05: handwritten 1 and 7 are sometimes confused (54 of 60 dates right), so OCR dates on prescriptions are not evidence. The printed names `Iyer` read as `lyer`, because the two letters look the same in this font.
Needs T01. Owns: `extraction/files`, `extraction/ocr`, `extraction/classify`.
Compare OCR engines first and record the choice.
**Done when** all 286 pages are classified correctly, boxes line up with the original image, and the comparison is in DECISIONS.

### T05 LLM extraction and reconciling
Status: done. Live LLM results are in EXTRACTION. With OCR alone, all 20 gold claims and all 60 transcribed claims give the expected decision, amount and clauses; the pack was also used to write the readers. On unseen made-up layouts OCR alone read 24 of 36 claims and sent the other 12 to an officer (D28). A non-India model is refused. 4,800 random single misreadings led to no silent wrong answer. Needs T02, T04. Owns: `llm/`, the rest of `extraction/`.
Left for T06: call `app.extraction.extract.extract`, save its values, lines and replies, call `create_llm` at worker start, and check the 60-second and worker-kill targets on the full pipeline.  Left for T10: measure the LLM on the gold claims again, now that pages are straightened.
Bedrock provider with the India check, a `none` provider, schema, prompts, reconciling, evidence.
**Done when** it meets the targets in EXTRACTION, a non-India model ID is refused, and claims still process with `LLM_PROVIDER=none`.

### T06 Pipeline and test hook
Status: done. All 60 pack claims go through the real queue and database with gold 20/20 on every field and exactly the seven flags. On the Compose stack 10 real claims were each ready in 8 to 12 s, and with the core off a claim ended `query` after 81 s. Tested with OCR only and the fake core. Left: `EVAL_AUTO_SUBMIT_TO_CORE` came with T12. Needs T03, T05, T07, T09. Owns: `jobs/steps`, `api/eval`. Start against stubs.
**Done when** contract tests pass, 10 claims sent one after another all reach `ready`, downloads to private addresses are blocked, and a core outage gives `query` rather than a hang.

### T07 Fraud
Status: done. From fixtures and core records, exactly the seven pack claims are flagged and the other 53 raise no flag and no issue; order and resend tests pass. Use `app.fraud.signals.check`. Left for T06: read and write the bill index under the advisory lock. Left for T05: fill `doubtful` and `amounts_agree`. Needs T01. Owns: `fraud/`.
**Done when** exactly the seven pack claims are flagged from fixtures, and the order and resend tests pass.

### T08 Clause explanations
Status: done. Tried with the real LLM on the gold claims: `evals/reports/2026-12-26-explanations.md`. Suggested item types were tried with made-up answers only, because no gold claim has an unfamiliar item. An unfamiliar item always goes to an officer, also when the LLM suggests its type (D60). Needs T03, T05. Owns: `explain/`, `jobs/explain`, `extraction/items`.
Item mapping, summary, quote checking.
**Done when** every quote shown is verbatim in the right plan's wording, and a made-up quote or amount is dropped in a test.

### T09 Core adapter
Status: done. Every test in CORE_ADAPTER passes against the fake core, including a worker killed before and after the core got the decision. The reply formats of `SubmitClaimDecision` and `GetClaimStatus` are still a guess. Needs T02. Owns: `core_adapter/`, `tests/fake_core/`.
For T06: `get_client()`, `get_policy(number, within=90)`, `policies.cached` and `policies.save`; `CoreUnavailable` and `CoreRefused` both mean `policy_unverified`. For T12: call `outbox.queue_decision(session, decision)` in the transaction that saves the decision, and `outbox.retry_failed` for the Retry button.
**Done when** every test in CORE_ADAPTER passes. No test touches the real core.

### T10 Evals
Status: done. `make eval` runs every suite that needs no scans, fails on 21 gates and runs in CI. On three sets of 48 claims in layouts new to the reader (E, F, G): nothing wrong without an officer, but 16 to 20 of 24 clean claims go to an officer, and set F raised 8 false fraud alarms, since fixed. Made-up claims have no waiting-period rejects; those are covered by nine pack claims and the rules tests. The LLM on the gold scans (`--scans 20 --llm`): 20/20, ₹0.14 a claim. Left: quotes with T08. Needs T06. Owns: `evals/`.
All suites, plus a small generator for new claims (new names, amounts, layouts, date formats, planted fraud, waiting-period rejects).
**Done when** `make eval` writes a report from a clean checkout, and gates fail the build when broken.

### T11 Workbench: queue and claim view
Status: done. In a browser, on 15 pack claims and one upload with sideways and upside-down photos, all 412 values, lines and finding links opened their page and showed their highlight. Tests check over all 60 pack claims that every line and field has a place and that the steps add up from billed to payable. Also built: login, upload, take and put back, process again. Needs T02. Owns: `frontend/`, `api/claims`, `api/sessions`, `workbench.py`, `users.py`.
**Done when** every field and line opens and highlights its source on scans and tilted photos.

### T12 Decisions, audit view, metrics
Status: done. 29 tests with the fake core, including upload, override, submit, confirm and audit in one go, and two officers deciding at the same moment. The dialogs, audit trail, metrics and the core Retry button were tried in a browser on a local stack. Not tried: a decision sent to the real core. The decision dialog does not fit a phone screen. Needs T09, T11. Owns: `api/decisions.py`, `reports.py`, `frontend/src/{Decide,AuditView,MetricsView}.tsx`.
**Done when** the end-to-end test passes, an override without a reason is refused, and two officers cannot both decide.

### T13 Deployment
Status: doing. Runs on a server in Mumbai at https://insurance-ocr-pushan.duckdns.org; `scripts/check_site.py` passes, and passed after a reboot at its first address. Written: `deploy/setup.sh`, `deploy/compose.prod.yaml`, HTTPS, daily dumps with a tested restore, and the pack's bills in the duplicate index (`app/seed.py`). Since 26 Dec it reads with the LLM as well (`gemma4`); one made-up claim went through it for ₹0.04. On 25 Dec, with OCR alone, the 20 gold claims went through its test hook: 20/20. They were sent at once and took 165 to 185 s, because the queue reads the pages of every claim before it finishes the first; 92 files, 2 CPUs. Since then older claims are finished first: in a local copy on 2 CPUs the first of 20 was ready after 13 s and the last after 64 s, not yet timed on the server. Left: the hook check after a reboot, and running `setup.sh` again after each push. Needs T06. Owns: `deploy/`. Ask the human before deploying.
Mumbai VM, TLS, backups, the pack's bills in the duplicate index when `SEED_PACK=true`, `EVAL_HOOK_ENABLED=true`, on-prem instructions.
**Done when** the `hook` suite passes against the public URL and still passes after a reboot.

### T14 Change request
Status: done, live since 25 Dec. 15 of 15 cases, gold 20/20, and the 60 pack claims moved to 2027 equal the reference. Tried in a browser on a local stack with a fake core. Needs T03. Owns: `rules/data/rules-2027.1.yaml`, `evals/change_request.json`, `tools/evals.py`.
See CHANGE_REQUEST. **Done when** its cases pass, old gold is still 20/20, and the changelog and evals are updated.

### T15 Bonus
Status: todo. Needs T12. Must work on the live site.
In order: officer chat; on-prem Compose (mostly T13); Hindi handwriting, if time allows.

### T16 Discovery and rollout
Status: done, in `docs/DISCOVERY_AND_ROLLOUT.md`, with measured numbers.

### T17 Docs, demo, submission
Status: doing. README, ARCHITECTURE and `docs/DEMO.md` (demo script, answers, text for the form) are written. Left: test login, trying the demo on the live site, removing the working docs, submitting. Needs T13.
README with setup, results, known limits and residency; demo script; answers to the three walkthrough questions. The human submits.
