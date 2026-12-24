# Starr Health Claims Copilot

Reads scanned hospital claims, works out the payable amount with a policy clause on every line, flags fraud, and lets an officer approve before the decision goes to the insurer's SOAP core.

**Status: early build.** The specs, rules reference and test fixtures exist. The API, worker, database and web shell run locally, but no claim can be processed yet and nothing is deployed.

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

## Test logins

None yet. Officer accounts arrive with the workbench.

## Feature status

| Requirement | Status |
|---|---|
| M1 Discovery, architecture, rollout | Draft |
| M2 Ingestion and extraction | Job queue with retries and crash recovery built and tested. Pages are read and sorted locally (286 of 286 correct); fields and bill lines are picked out by OCR with their position, and compared with an LLM reading when one is available. OCR alone gives the expected result on all 60 pack claims, which were also used to build it. On made-up layouts it had not seen, it read 24 of 36 claims fully and sent the other 12 to an officer, none wrong. The LLM reading works with two providers, tested only against stand-ins, not a live model. Not connected to the job queue yet |
| M3 Adjudication | Rules engine built and tested on values read from the documents, not connected to the job queue yet. 20/20 on gold, which is also the set the rules were derived from. LLM clause explanations not started |
| M4 Fraud signals | Checks built and tested on values read from the documents, not connected to the job queue yet. All 7 suspicious pack claims flagged, no false alarms on the other 53; gold confirms 2 of the 7 |
| M5 Officer workbench | Spec only |
| M6 SOAP core adapter | Shared session, retries, submitting once and in order, and reconciling are built and tested against a fake core. Only login and policy lookup have been seen working on the real core; the reply formats for submitting and status are assumed from its published contract. No officer screen sends decisions yet |
| M7 Change request | Waiting for the text |
| G1 Evals | Spec only |
| G2 Audit trail | Append-only log built and tested; records processing steps. Officer actions follow with the workbench |
| Docker Compose install (bonus) | Skeleton runs locally |
| Live link | Not deployed |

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

Add a row whenever AI does a meaningful piece of work.
