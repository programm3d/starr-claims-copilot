# Demo and walkthrough

## Before the demo

1. Create a login on the server (see "Test logins" in the README) and sign in at https://insurance-ocr-pushan.duckdns.org.
2. In the queue, look for CLM003, CLM008 and CLM012. They came through the test hook.
3. No decision on the live site goes to the core (`CORE_SUBMIT_ENABLED=false`), because the login is public. If asked, show the core tests instead: `backend/tests/integration/test_core_submission.py`.

## Demo, about 5 minutes

| Show | Say |
|---|---|
| **Queue** | "Oldest first. Each claim already has a recommendation, an amount and its flags." |
| **CLM003**, the amount | "Billed ₹1,39,300, payable ₹83,767. The policy allows a room of ₹10,000 a day, and this one cost ₹18,000." |
| Click the room rent line | "It opens the place on the scan where the number was read." |
| Click clause 4.2 | "The policy text itself. Nursing and doctor visits are cut in the same proportion, 10 to 18. Medicines are not." |
| In plain words | "AI wrote this after the amount was fixed. Each quote is checked word for word against the policy, or it is not shown." |
| How we got here | "From billed to payable, step by step. It adds up on the screen." |
| **CLM012**, cataract | "Billed ₹1,07,800, but this plan pays at most ₹40,000 for a cataract. Clause 4.3." |
| **CLM008**, a flag | "The printed total is ₹97,250, but the lines add up to ₹57,250. So it is a query, not a rejection: an officer looks." |
| Override, change an amount, give a reason, confirm | "The recommendation stays next to what the officer decided. The reason is kept." |
| Audit trail | "Every step, every view and every decision, with versions. It cannot be edited." |
| Metrics, with "Include test claims" ticked | "Turnaround, time and cost of each step, and every override with its reason." |

To show the duplicate check, upload the files of any pack claim with "Add a claim". It is flagged as already used.

If a claim is missing, use any other. If the site is down, run it locally with `docker compose up --build --wait`.

## The three questions

**Which decisions did you keep out of the LLM, and why?**
All of them. Amounts, limits, waiting periods, co-pay, fraud flags and the decision come from plain code. The LLM copies what is printed on a page into a form, and explains the result once it is fixed. It can also suggest what an unfamiliar bill item is, but then an officer always checks. The same claim must always pay the same, and an officer or auditor must be able to follow why. An LLM can also "correct" a tampered total, so when OCR reads a value the same way twice, the LLM cannot overrule it.
*In the code:* `rules/engine.py` and `fraud/signals.py` import nothing from `llm/`, and a test enforces it. The comparison is in `extraction/reconcile.py`.

**How can an officer trust a number?**
They can check it in one click: every value opens its place on the scan, every deduction has its clause, and the steps add up on screen. Where OCR and the LLM both read a value, they are compared. If something is missing or does not agree, the claim is a query with the reason, not a guess. On 144 made-up claims in 18 new layouts, no wrong decision went through without an officer.
*The weak side:* in unfamiliar layouts many clean claims go to an officer too, 17 of 24 in the last set with OCR alone.

**How did you handle the change request?**
Each version of the rules is a whole file, chosen by admission date. 2026.1 was not touched, so claims already in the queue keep their result. A 2027 claim worked out with the old rules cannot be decided until it is processed again. I worked out 15 cases by hand from the client's text first: the old code got 3 right, the new code 15. It was live the same evening I read it, 25 Dec.
*To be honest about time:* it unlocked on 23 Dec, and I read it on 25 Dec.

## Other questions to expect

| Question | Short answer |
|---|---|
| What happens if the worker crashes? | It holds a job on a 30-second lease. When the lease ends, another try starts, and late results of the first are dropped |
| How do you avoid sending a decision twice? | A fixed `RequestId` per decision, saved before sending. After a lost reply we ask the core what it has |
| Did you try the core for real? | Login and member lookup, yes. Sending only against a copy I wrote from the contract, because the real one has no undo |
| Is the data in India? | Server, files and backups are in Mumbai. Sarvam says it processes in India, but I do not have that in writing, so only synthetic claims go there |
| Why Postgres as a queue? | The job, the claim and the audit entry are saved together, and it is one service less to run. 4 claims a minute is a small load |
| What would you do next? | Read more layouts, a chat for officers about one claim, and one run of the sending step with the client's IT |

## Text for the submission form

"What you built, in 3 lines", at most 600 characters:

> Reads scanned hospital claims with OCR and an LLM, works out the payable amount with a policy clause for every deduction, flags fraud, and lets an officer approve before one safe push to the SOAP core.
> Python, Postgres and React on one server in Mumbai. The LLM reads and explains; plain code decides all money. Gold: 20/20. In new layouts, unsure claims go to an officer: 0 of 144 wrong without one.
> Next: more bill layouts, a chat about each claim, and testing the sending step with the client's IT.

## Before submitting

- [ ] The live link opens in a private window
- [ ] A test login is in the README and works
- [ ] GitHub's tests are green on the last commit
- [ ] The repo is public and has README.md and ARCHITECTURE.md
- [ ] The Sarvam account has credit until 31 Jan, with auto top-up off. The site works without it, but reads with OCR alone
- [ ] The AWS server and the domain stay on until 31 Jan
