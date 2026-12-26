# Starr Health Claims Copilot

Reads scanned hospital claims, works out the payable amount with a policy clause on every line, flags fraud, and lets an officer approve before the decision goes to the insurer's SOAP core.

**Status: early build.** The specs, rules reference and test fixtures exist. The API, worker, database and web shell run locally, and claims sent to the test hook are processed to a recommendation. Officers can sign in, work through the queue, check every value against the scan, and accept, override or send back each claim. It runs on one server in Mumbai: https://insurance-ocr-pushan.duckdns.org

- Design: [ARCHITECTURE.md](ARCHITECTURE.md)
- Discovery and rollout plan: [docs/DISCOVERY_AND_ROLLOUT.md](docs/DISCOVERY_AND_ROLLOUT.md)
- Work plan: [docs/TASKS.md](docs/TASKS.md). Coding agents start at [AGENTS.md](AGENTS.md)
- Decisions and open questions: [docs/DECISIONS.md](docs/DECISIONS.md)

## Setup

Needs Python 3.12. The scans (55 MB) are not in git; the download link is in [docs/PROBLEM_STATEMENT.md](docs/PROBLEM_STATEMENT.md).

```
cp .env.example .env                  # then fill in the LLM settings
python reference/rules_reference.py   # rules check against the 20 gold claims
python scripts/fetch_policies.py      # caches member records from the sandbox core
```

Run the app (needs Docker; `.env` is optional):

```
docker compose up --build --wait      # then open http://localhost:8080
docker compose run --rm --build tools pytest
docker compose down
```

To read pages with an LLM as well, set one of these in `.env`:

- **Sarvam AI**: in its settings switch off model training and set data retention to 0 days. Then set `LLM_PROVIDER=sarvam`, `LLM_MODEL=gemma4` and `SARVAM_API_KEY`.
- **Amazon Bedrock**: create an IAM user with [deploy/bedrock-policy.json](deploy/bedrock-policy.json). Then set `LLM_PROVIDER=bedrock`, `LLM_MODEL` and its keys.

Then check the connection. It sends one made-up page:

```
docker compose run --rm --build --no-deps worker python -m app.llm.check
```

With `make`, use `make up`, `make test`, `make lint` and `make eval`.

## Deploy on one server

The same steps work on a cloud server or on the insurer's own machine. Needs Ubuntu 24.04, 2 CPUs, 4 GB of memory, 30 GB of disk, ports 80 and 443 open, and a name that points to the server.

```
curl -fsSLO https://raw.githubusercontent.com/programm3d/starr-claims-copilot/main/deploy/setup.sh
bash setup.sh claims.example.org
```

It installs Docker, writes a `.env` with random passwords, gets a certificate and starts everything. The stack comes back by itself after a reboot. Run it again to update. Without an LLM the pages are read by OCR alone, and claim documents then never leave the server. The live site uses an LLM since 26 Dec 2026, so its page images go to Sarvam AI.

On AWS in Mumbai (`ap-south-1`): one instance with 4 GB such as `c7i-flex.large`, a 30 GB encrypted gp3 disk, an Elastic IP so the address stays, and a security group with 80 and 443 open to all and 22 to your own address only.

Check it from another computer:

```
python scripts/check_site.py https://claims.example.org
```

The database is dumped every day and the last 7 dumps are kept on the same disk. Take disk snapshots as well, since they also cover the claim files and a lost disk. To restore the newest dump:

```
sudo docker compose stop api worker
sudo docker compose exec -T backup sh -c 'pg_restore --clean --if-exists --exit-on-error --dbname=claims "$(ls /backups/claims-*.dump | tail -1)"'
sudo docker compose up -d --wait
```

The test hook has no login, as the brief asks. Anyone who knows the address can send claims, and each one costs LLM money if an LLM is set. Keep a spending limit at the provider.

## Test logins

Create an account; the command prints its password once. Run it again to replace a lost password. Add `--admin` for an admin.

```
docker compose exec api python -m app.users officer1 "First Officer"
```

## Feature status

| Requirement | Status |
|---|---|
| M1 Discovery, architecture, rollout | Draft |
| M2 Ingestion and extraction | Job queue with retries and crash recovery built and tested. Pages are read and sorted locally (286 of 286 correct); fields and bill lines are picked out by OCR with their position, and compared with an LLM reading when one is available. OCR alone gives the expected result on all 60 pack claims, which were also used to build it. On made-up layouts with unfamiliar wording, most claims go to an officer and none passes wrongly without one (see Evals). The LLM reading works with two providers; one has been tried live on 50 made-up or synthetic claims. Runs as part of the claim pipeline |
| M3 Adjudication | Rules engine built and runs in the claim pipeline. 20/20 on gold, which is also the set the rules were derived from. LLM clause explanations not started |
| M4 Fraud signals | Checks built and run in the claim pipeline. All 7 suspicious pack claims flagged, no false alarms on the other 53; gold confirms 2 of the 7 |
| M5 Officer workbench | Login, queue, claim view with source highlights, clause texts, upload and processing again built and checked in a browser. Accept, override with a reason, send back, audit trail and metrics built and tested with a fake core |
| M6 SOAP core adapter | Shared session, retries, submitting once and in order, and reconciling are built and tested against a fake core. Only login and policy lookup have been seen working on the real core; the reply formats for submitting and status are assumed from its published contract. Officers' decisions are sent from the workbench |
| M7 Change request | Live since 25 Dec 2026: day-care claims, the co-pay outside the network, and rules by admission date. See [below](#change-request-before-and-after) |
| G1 Evals | `make eval` measures reading, amounts, decisions, clauses and fraud, and fails if a gate breaks; it runs in CI. See [below](#evals). Cost with the LLM on is not in the report yet |
| G2 Audit trail | Append-only log built and tested; records every processing step, officers' views and decisions with before and after, and what the core answered. Shown per claim, with a JSON download |
| Docker Compose install (bonus) | One script sets up a server with HTTPS, backups and restart. Runs on a server in Mumbai and came back by itself after a reboot |
| Live link | https://insurance-ocr-pushan.duckdns.org. Reads with OCR alone for now. All 20 gold claims sent to its test hook on 25 Dec matched gold in every field, amount, decision and clause. Sent all at once, they were ready after 165 to 185 seconds |

## Change request, before and after

For admissions from 1 Jan 2027, day-care claims have no room limit, and hospitals outside the network carry a 15% co-pay, at most 30% together with the age co-pay. Earlier admissions keep the old rules. How it works and how it was rolled out: [docs/CHANGE_REQUEST.md](docs/CHANGE_REQUEST.md).

| Eval | Before | After |
|---|---|---|
| Gold claims with the right decision, amount and clauses | 20/20 | 20/20 |
| New cases with everything right | 3/15 | 15/15 |
| New cases with the exact amount | 7/15 | 15/15 |
| Average error of the amount in the new cases | ₹4,185 | ₹0 |

"Before" is the code as it was before the change, run on the same cases. The [15 cases](evals/change_request.json) were worked out by hand from the client's text: 5 on the hospital network alone, 4 on day care, 2 on both together, and 4 on 2026 admissions that keep the old rules.

The report with `--only 2026.1` shows 4 instead of 3, because it uses the old rules with today's list of treatments.

## Evals

Run `make eval`, or the line for it in [docs/specs/EVALS.md](docs/specs/EVALS.md). Full reports: [evals/reports](evals/reports). OCR alone, no LLM:

| 26 Dec 2026 | 20 gold claims | Set E, first score | Set F, first score | Set G, first score |
|---|---|---|---|---|
| F1 of the five fields | 100% | 92.6% | 85.2% | 92.0% |
| F1 of bill lines (category and amount) | 100% | 91.3% | 87.2% | 92.4% |
| Exact payable amount | 20/20 | 40/48 | 24/48 | 30/48 |
| Right decision | 20/20 | 32/48 | 28/48 | 31/48 |
| Wrong without an officer seeing it | 0 | 0 | 0 | 0 |
| Clean claims sent to an officer | 0 | 16 of 24 | 20 of 24 | 17 of 24 |
| Fraud caught | 2 of 2 | 21 of 24 | 16 of 24 | 20 of 24 |
| False fraud alarms | 0 | 0 | 8 | 0 |

The gold score is not evidence for unseen claims: the rules and the reader were built with those claims. Sets E, F and G are the honest test: 48 made-up claims each, in 6 layouts with their own wording, drawn after the reader was finished and scored before any change to it. After each score the reader was improved with that set, then the next one was drawn.

What this shows: with OCR alone, about two of three clean claims in a layout with unfamiliar wording go to an officer. That share did not fall from E to G. What did change is safety: set F raised 8 false fraud alarms, set G none. Every fraud that was not flagged also went to an officer. On the sets as they are read now, 0, 4 and 8 of the 24 clean claims go to an officer, but those layouts are no longer new.

From the scans, one gold claim takes 3.4 s (9 of 10 within 3.7 s) on 2 CPUs of a laptop, nearly all of it OCR. Downloads and the insurer's core come on top. With the LLM as second reader, as on the live site, the gold claims are also 20/20 on decision, amount, fields and clauses, at 8.3 s (9 of 10 within 9.5 s) and ₹0.14 a claim.

## AI usage log

| Date | What AI did | How it was checked |
|---|---|---|
| 23 Dec 2026 | An AI coding agent read the claims pack, transcribed the 60 claims, and drafted the specs, rules reference, fixtures and policy fetch script | Rules run against the 20 gold claims; unclear bills re-read from the images; fetch script run against a fake core |
| 23 Dec 2026 | An AI coding agent wrote the project skeleton (T01): API, worker, web shell, Compose, CI | Lint, types and 21 tests; clean-checkout start; database outage test |
| 23 Dec 2026 | An AI coding agent wrote the rules engine (T03) and its tests | 994 tests; equal to the reference on all 60 claims; 8 deliberate breakages all caught by the tests |
| 23 Dec 2026 | An AI coding agent wrote the fraud checks (T07) and their tests | All 60 pack claims in both arrival orders; 13 deliberate breakages, 12 caught at first and a test added for the other |
| 23 Dec 2026 | An AI coding agent wrote the database schema, job queue and audit log (T02) and their tests | Tests on real Postgres including a killed worker process; 11 deliberate breakages all caught; outage tests on the full stack |
| 23 Dec 2026 | An AI coding agent compared two OCR engines and wrote page reading and sorting (T04) | Every page of the pack against the checked transcription; boxes viewed on the originals; 17 deliberate breakages all caught; network traffic checked |
| 23 Dec 2026 | An AI coding agent wrote field extraction, the LLM client with its India check, and the comparison of the two readings (T05) | All 60 claims from saved OCR words to decision; 8 claims from the images; 4,800 random misreadings, which exposed a false fraud flag, now fixed; 20 deliberate breakages, all caught after tests were added for those first missed |
| 23 Dec 2026 | An AI coding agent tested the OCR reader on made-up claims in 14 new layouts and generalised it | One set used for fixing, one kept unseen until the fixes were done; false fraud flags found and fixed; 11 deliberate breakages, 9 caught at first, then one test and one simplification added |
| 24 Dec 2026 | An AI coding agent wrote the core adapter and a fake core (T09) | Tests against a fake core, including a worker killed while sending; 26 deliberate breakages, 23 caught at first, then two tests and one simplification added |
| 24 Dec 2026 | An AI coding agent added a second LLM provider | Tests against a local stand-in server for errors, retries, redirects and key safety; no live call yet |
| 25 Dec 2026 | An AI coding agent wrote the claim pipeline and test hook (T06) | All 60 pack claims through the real queue and database; 10 real claims on the running stack; core outage |
| 25 Dec 2026 | An AI coding agent wrote the officer workbench (T11) | 25 API tests; all 412 source links on 16 claims clicked in a browser, with turned and tilted photos; this found a page image that stayed empty while a claim was processed, now fixed |
| 25 Dec 2026 | An AI coding agent wrote the deployment files (T13) | Setup script in a clean Ubuntu container; the production stack run locally with HTTPS, a restart, and a restore after deleting data; later a real server, checked from outside and after a reboot |
| 25 Dec 2026 | An AI coding agent wrote officer decisions, the audit view and metrics (T12) | 29 tests written first, with a fake core; the screens tried in a browser, which found a dialog where Enter cancelled instead of confirming, now fixed |
| 25 Dec 2026 | An AI coding agent built the change request (T14) | Expected amounts worked out by hand first, and an independent reference written; all 60 pack claims moved to 2027; 30 drawn and scanned day-care claims; the upgrade tried on a database with old claims; 13 deliberate breakages, 11 caught at first and tests added for the other two |
| 26 Dec 2026 | An AI coding agent built the evals (T10) | Metric tests worked out by hand; expected amounts from the independent reference; 48 new claims drawn, looked at and scored once; 8 deliberate breakages, all caught by the gates |
| 26 Dec 2026 | An AI coding agent widened the OCR reader with sets E, F and G | F and G each scored once before the reader changed for them; 5,760 random missed words, false fraud flags down from 86 to 4; 17 deliberate breakages, 16 caught at first and one test corrected |

Add a row whenever AI does a meaningful piece of work.
