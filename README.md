# Starr Health Claims Copilot

Reads scanned hospital claims, works out the payable amount with a reason on every line and a policy clause for every deduction, flags fraud, and lets an officer approve before the decision goes to the insurer's SOAP core.

**Live: https://insurance-ocr-pushan.duckdns.org**, on one server in Mumbai. All claims are synthetic.

How a claim moves: files arrive by upload or the test hook, OCR and an LLM each read the pages, and the two readings are compared. Plain code then checks for fraud and works out the amount. An officer accepts, changes or sends back the result, and the decision goes to the core once.

- **The LLM never decides money.** It copies what is printed and, once the result is fixed, explains it. Amounts, dates, fraud flags and decisions come from code.
- **Unsure means an officer looks.** Missing or conflicting evidence makes the claim a `query` with a reason, never a guess.
- **Every number can be checked.** Click a value to see where it stands on the scan, and a clause to read the policy text.

| | |
|---|---|
| Design, data model, trade-offs | [ARCHITECTURE.md](ARCHITECTURE.md) |
| Discovery and rollout plan | [ARCHITECTURE.md](ARCHITECTURE.md#discovery-and-rollout-plan) |
| Evals and reports | [below](#evals), [evals/reports](evals/reports) |
| Changes | [CHANGELOG.md](CHANGELOG.md) |

## Setup

Needs Docker only.

```
docker compose up --build --wait      # then open http://localhost:8080
docker compose exec api python -m app.users officer1 "First Officer"   # prints a password once
docker compose run --rm --build tools pytest
docker compose down
```

It runs without any settings, reading with OCR alone. For the core and an LLM, copy `.env.example` to `.env` and fill it in. The example holds the published sandbox login and no secrets.

To read pages with an LLM as well, set one of these in `.env`:

- **Sarvam AI**: in its settings switch off model training and choose the shortest data retention. Then set `LLM_PROVIDER=sarvam`, `LLM_MODEL=gemma4` and `SARVAM_API_KEY`.
- **Amazon Bedrock**: create an IAM user with [deploy/bedrock-policy.json](deploy/bedrock-policy.json). Then set `LLM_PROVIDER=bedrock`, `LLM_MODEL` and its keys.

Then check the connection. It sends one made-up page:

```
docker compose run --rm --build --no-deps worker python -m app.llm.check
```

The 60 scanned claims (55 MB) are not in git; they are in the [claims pack](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832538736-starr_claims_v1.zip). The tests use saved OCR words instead, so they run without them. To check the rules against the 20 gold claims with Python 3.12 alone: `python reference/rules_reference.py`.

| With `make` | Without |
|---|---|
| `make up` | `docker compose up --build --wait` |
| `make test` | `docker compose run --rm --build tools pytest` |
| `make lint` | `docker compose run --rm --build --no-deps tools sh -c "ruff check . && ruff format --check . && mypy ."` and `docker compose build web` |
| `make eval` | `docker compose run --rm --build --no-deps tools sh -c "python ../reference/rules_reference.py && python -m tools.evals"` |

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

| Live site | User name | Password | Role |
|---|---|---|---|
| https://insurance-ocr-pushan.duckdns.org | `reviewer` | `8n_KM2722mqEYjlg` | Officer |

All claims there are synthetic. Open CLM003 for a room rent deduction, CLM012 for the cataract limit and CLM008 for a fraud flag. For the metrics, tick "Include test claims".

On your own installation, create an account; the command prints its password once. Run it again to replace a lost password. Add `--admin` for an admin.

```
docker compose exec api python -m app.users officer1 "First Officer"
```

On the live site, decisions on uploaded claims are sent to the sandbox core, where they cannot be undone. Decisions on claims from the test hook stay in the copilot. The screen says which it is before you confirm. `CORE_SUBMIT_ENABLED=false` keeps every decision here.

## Feature status

| Requirement | Status |
|---|---|
| M1 Discovery, architecture, rollout | Done: [plan](ARCHITECTURE.md#discovery-and-rollout-plan) and [ARCHITECTURE.md](ARCHITECTURE.md) |
| M2 Ingestion and extraction | Done. Several files per claim, a queue with retries, crash recovery and progress. Pages are sorted into types (286 of 286 right in the pack). OCR and an LLM read each page and are compared |
| M3 Adjudication | Done: rules in code, a clause for every deduction, the policy text one click away. With an LLM set, it explains each cited clause in plain words. A quote that is not word for word in the policy, or a figure that is not in the result, is dropped. [Tried with the real LLM](evals/reports/2026-12-26-explanations.md) on the gold claims |
| M4 Fraud signals | Done: duplicate bills, impossible dates, totals that do not add up, name or age mismatch. 7 suspicious pack claims flagged, none of the other 53. Gold confirms 2 of the 7 |
| M5 Officer workbench | Done: login, queue, claim view with source highlights, accept, override with a reason, send back, upload, metrics |
| M6 SOAP core adapter | Done: sessions, retries, one submission per decision, reconciling. Failures are tested against a fake core. On 27 Dec 2026 a decision from the live site was sent to the real sandbox and confirmed by it, reference and amount equal |
| M7 Change request | Done, live since 25 Dec 2026. See [below](#change-request-before-and-after) |
| G1 Evals | Done: `make eval`, also in CI. See [below](#evals) |
| G2 Audit trail | Done: append-only, for every step, view and decision, with a JSON download |
| Bonus: Docker Compose install | Done: one script for a server with HTTPS, backups and restart |
| Bonus: officer chat, handwritten Hindi | Not done |

## Known limits

- **Unfamiliar bill layouts often go to an officer.** With OCR alone, 17 of 24 clean claims did in the last new set. None passed wrongly without one.
- **One decision has been sent to the real sandbox core.** Lost replies and repeated sending were tested only against a fake core.
- **India-only processing by the LLM provider is not confirmed in writing**, so only synthetic claims may go there. See [ARCHITECTURE.md](ARCHITECTURE.md#data-residency).
- **When a small deduction still counts as `approve`** is not in the policies. We use 95% of the bill, which fits the gold claims.
- **The test hook is open to anyone, as the brief asks.** Its requests are checked and limited in size, but not in number, so many of them would delay other claims and use up LLM credit. Then OCR goes on alone.
- **One server.** No automatic failover. Not tested with more than 20 claims at once, nor with many at once and the LLM on.

## Change request, before and after

For admissions from 1 Jan 2027, day-care claims have no room limit, and hospitals outside the network carry a 15% co-pay, at most 30% together with the age co-pay. Earlier admissions keep the old rules.

A claim is day care when the discharge summary says so, or when both dates are the same. The network comes with the claim, or from what an officer last said about the hospital. If it is not known, the claim goes to an officer.

| Eval | Before | After |
|---|---|---|
| Gold claims with the right decision, amount and clauses | 20/20 | 20/20 |
| New cases with everything right | 3/15 | 15/15 |
| New cases with the exact amount | 7/15 | 15/15 |
| Average error of the amount in the new cases | ₹4,185 | ₹0 |

"Before" is the code as it was before the change, run on the same cases. The [15 cases](evals/change_request.json) were worked out by hand from the client's text: 5 on the hospital network alone, 4 on day care, 2 on both together, and 4 on 2026 admissions that keep the old rules.

The report with `--only 2026.1` shows 4 instead of 3, because it uses the old rules with today's list of treatments.

How it was rolled out without breaking claims in the queue:

- Each version of the rules is a whole file, chosen by admission date, and 2026.1 was not touched. A 2026 claim gives the same result before and after.
- A 2027 claim worked out with the old rules cannot be decided until it is processed again.
- The database only gained one table and one column. The upgrade was tried on a database with old claims, forward and back.
- The test hook gained one key, `claim_type`. A test checks that nothing else changed.

It was opened on 23 Dec 2026, read by us on 25 Dec in the evening, and live the same day at 23:01 IST. See the [CHANGELOG](CHANGELOG.md).

## Evals

Run `make eval`. It also runs in CI and fails if a gold claim, a change request case or a fraud check gets worse. Full reports: [evals/reports](evals/reports). It needs no LLM, so it is free and repeatable:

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

**With the LLM** (`gemma4`, 26 Dec 2026):

| | OCR alone | OCR and LLM |
|---|---|---|
| 20 gold claims: decision, amount, fields and clauses right | 20/20 | 20/20 |
| Time for one gold claim, median | 3.4 s | 8.3 s |
| LLM cost of reading one gold claim | ₹0 | ₹0.14 |
| Set G, right decision, reader from before sets E, F and G | 24/48 | 31/48 |
| Set G, right decision, today's reader | 40/48 | 43/48 |
| Set G, wrong without an officer, either reader | 0 | 0 |

Explaining the result takes one more call after the claim is ready: about 1.6 s and ₹0.05 a claim.

The LLM helps most in layouts the OCR rules do not know.

Times are from the scans on 2 CPUs of a laptop. Downloads and the insurer's core come on top. On the live server, reading with OCR alone, all 20 gold claims sent at once on 25 Dec 2026 matched gold and were ready after 165 to 185 s. Since then the first claims are finished first.

## AI usage log

| Date | What AI did | How it was checked |
|---|---|---|
| 23 Dec 2026 | An AI coding agent read the claims pack, transcribed the 60 claims, and drafted the specs, rules reference, fixtures and policy fetch script | Rules run against the 20 gold claims; unclear bills re-read from the images; fetch script run against a fake core |
| 23 Dec 2026 | An AI coding agent wrote the project skeleton: API, worker, web shell, Compose, CI | Lint, types and 21 tests; clean-checkout start; database outage test |
| 23 Dec 2026 | An AI coding agent wrote the rules engine and its tests | 994 tests; equal to the reference on all 60 claims; 8 deliberate breakages all caught by the tests |
| 23 Dec 2026 | An AI coding agent wrote the fraud checks and their tests | All 60 pack claims in both arrival orders; 13 deliberate breakages, 12 caught at first and a test added for the other |
| 23 Dec 2026 | An AI coding agent wrote the database schema, job queue and audit log and their tests | Tests on real Postgres including a killed worker process; 11 deliberate breakages all caught; outage tests on the full stack |
| 23 Dec 2026 | An AI coding agent compared two OCR engines and wrote page reading and sorting | Every page of the pack against the checked transcription; boxes viewed on the originals; 17 deliberate breakages all caught; network traffic checked |
| 23 Dec 2026 | An AI coding agent wrote field extraction, the LLM client with its India check, and the comparison of the two readings | All 60 claims from saved OCR words to decision; 8 claims from the images; 4,800 random misreadings, which exposed a false fraud flag, now fixed; 20 deliberate breakages, all caught after tests were added for those first missed |
| 23 Dec 2026 | An AI coding agent tested the OCR reader on made-up claims in 14 new layouts and generalised it | One set used for fixing, one kept unseen until the fixes were done; false fraud flags found and fixed; 11 deliberate breakages, 9 caught at first, then one test and one simplification added |
| 24 Dec 2026 | An AI coding agent wrote the core adapter and a fake core | Tests against a fake core, including a worker killed while sending; 26 deliberate breakages, 23 caught at first, then two tests and one simplification added |
| 24 Dec 2026 | An AI coding agent added a second LLM provider | Tests against a local stand-in server for errors, retries, redirects and key safety |
| 25 Dec 2026 | An AI coding agent wrote the claim pipeline and test hook | All 60 pack claims through the real queue and database; 10 real claims on the running stack; core outage |
| 25 Dec 2026 | An AI coding agent wrote the officer workbench | 25 API tests; all 412 source links on 16 claims clicked in a browser, with turned and tilted photos; this found a page image that stayed empty while a claim was processed, now fixed |
| 25 Dec 2026 | An AI coding agent wrote the deployment files | Setup script in a clean Ubuntu container; the production stack run locally with HTTPS, a restart, and a restore after deleting data; later a real server, checked from outside and after a reboot |
| 25 Dec 2026 | An AI coding agent wrote officer decisions, the audit view and metrics | 29 tests written first, with a fake core; the screens tried in a browser, which found a dialog where Enter cancelled instead of confirming, now fixed |
| 25 Dec 2026 | An AI coding agent built the change request | Expected amounts worked out by hand first, and an independent reference written; all 60 pack claims moved to 2027; 30 drawn and scanned day-care claims; the upgrade tried on a database with old claims; 13 deliberate breakages, 11 caught at first and tests added for the other two |
| 26 Dec 2026 | An AI coding agent built the evals | Metric tests worked out by hand; expected amounts from the independent reference; 48 new claims drawn, looked at and scored once; 8 deliberate breakages, all caught by the gates |
| 26 Dec 2026 | An AI coding agent widened the OCR reader with sets E, F and G | F and G each scored once before the reader changed for them; 5,760 random missed words, false fraud flags down from 86 to 4; 17 deliberate breakages, 16 caught at first and one test corrected |
| 26 Dec 2026 | An AI coding agent tested the LLM on set G and the gold claims, and switched it on for the live site | 48 and 20 claims compared with the known answers; one made-up claim through the live site |
| 26 Dec 2026 | An AI coding agent wrote the rollout plan, the demo notes and this README | Figures compared with the eval reports; commands run |
| 26 Dec 2026 | An AI coding agent wrote the clause explanations and the suggested types for unfamiliar bill items | Tests written first, with made-up LLM answers; 11 deliberate breakages, all caught; the screen tried in a browser with an invented quote, which was dropped; then the gold claims with the real LLM, every text read, which showed a skipped fraud clause and led to a better prompt |
| 26 Dec 2026 | An AI coding agent restyled the officer workbench, using the public AntiSlopUI design guide | Every screen looked at from 375 to 1440 pixels wide; text contrast calculated; all 25 source links of a claim stepped through by keyboard; full test suite |
| 27 Dec 2026 | An AI coding agent attacked a local copy of the whole system and fixed what broke | Malformed requests, 6,000 damaged files, scrambled document text, slow file servers, password guessing, simultaneous decisions and a stopped database, before and after the fixes; 48 new tests; full test suite and evals |

The product itself uses an LLM to read pages, to explain a finished result, and to suggest what an unfamiliar bill item is.
