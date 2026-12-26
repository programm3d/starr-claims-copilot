# Decisions and open questions

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | The LLM reads and explains; code decides | Amounts must be repeatable and auditable. The same claim must always pay the same |
| D2 | Two independent readings (OCR and vision LLM), reconciled | A misread digit looks like fraud. Agreement is a confidence measure we can defend |
| D3 | A vision model through a Bedrock `in.` profile, set by `LLM_MODEL` | Listed by AWS as processed only in Mumbai and Hyderabad, checked 23 Dec 2026. Newer models were not confirmed for India |
| D4 | Postgres as the queue | At 40,000 claims a month, under one a minute on average, a broker adds failure modes and no benefit |
| D5 | One VM with Compose | Deployable in the time we have, and the same files are the on-prem install |
| D6 | Officers approve every core submission in the pilot | `SubmitClaimDecision` has no undo |
| D7 | Core record wins over the ID card | The card can be altered |
| D8 | Seed pack claims into the duplicate index | Hidden fraud may reuse a pack bill |
| D9 | An unmatched bill item counts as billed but pays 0 until an officer places it (T03, 23 Dec) | Overpaying is harder to undo than asking. The claim is a `query` either way |
| D10 | An admission before the first policy start date is a `query` with payable 0, not a 3.1 reject (T03, 23 Dec) | The documents and the core contradict each other |
| D11 | If a stay used several rooms and a charge cannot be split, use the lowest ratio and `query` (T03, 23 Dec) | Never overstates the amount shown |
| D12 | When several co-pay rules apply, each is taken in turn on what is left (T03, 23 Dec) | Replaced by D49 |
| D13 | A value that may be misread never raises a fraud flag; it adds an issue and the claim is still a `query` (T07, 23 Dec) | A false accusation is worse than a second look |
| D14 | A missing bill number or printed total, or different stay dates on bill and summary, goes to an officer without a flag (T07, 23 Dec) | The check could not be done, which is not evidence of fraud |
| D15 | Names match in any word order, with initials, or with a middle name missing (T07, 23 Dec) | These are common on real documents and are not mismatches |
| D16 | Results belong to a run, not to the claim (T02, 23 Dec) | The same `claim_id` can arrive again with other files, and older results must stay explainable |
| D17 | The API container applies migrations at startup, under a lock (T02, 23 Dec) | One command starts everything, and two containers starting together are safe |
| D18 | `/readyz` is 503 without a live worker (T02, 23 Dec) | A site that accepts claims but never processes them is not ready |
| D19 | RapidOCR, not Tesseract (T04, 23 Dec) | On all 286 pages, exact matches: dates 396/396 against 391, policy and bill numbers 204/204 against 202, totals 72/72 against 71, handwritten names 58/60 against 49. Its few misses were formatting (`5,300,00`), now repaired; Tesseract lost or changed digits. Tesseract was faster in that run (1.2 s against 2.2 s a page). It has a Hindi pack, so it may still be added for the Hindi bonus |
| D20 | No background cropping or denoising before OCR (T04, 23 Dec) | Straightening alone reads every checked value |
| D21 | Usage reporting in the OCR runtime is switched off, in the image and in code (T04, 23 Dec) | It is on by default and sends to servers outside India. With the switch, no network connection is made |
| D22 | OCR reads one piece of text at a time with little padding (T04, 23 Dec) | About 20% faster than the default. Printed text is read equally well and handwritten dates better (54 of 60, was 40). Forcing memory back to the system saves another 0.2 GB but makes reading up to half slower, so it is not used |
| D23 | OCR label rules and the LLM fill the same form with the text as printed; one set of parsers reads both (T05, 23 Dec) | The two readings stay independent and are compared like for like. OCR alone is enough for every printed field in the pack |
| D24 | If OCR reads a value the same way twice, the LLM cannot overrule it, even when its value fits the other pages or the total (T05, 23 Dec) | A model may "correct" a tampered date or total. Such a difference goes to an officer |
| D25 | One reader alone gives medium confidence; low only if OCR was unsure of a word that matters. An unsure room rate is accepted when rate × days equals the printed rent (T05, 23 Dec) | Otherwise 32 of 60 claims went to an officer over a faint "@" or "x" |
| D26 | A doubtful admission date is not used to judge ages, and years outside 1900 to 2099 are not dates (T05, 23 Dec) | A misread year made every age look wrong and raised a false fraud flag |
| D27 | OCR words of all pages are saved in `fixtures/ocr_words.json.gz` (T05, 23 Dec) | The scans are not in git, so CI can test extraction to decision without them. The data is synthetic |
| D28 | The OCR reader is also tested on 84 made-up claims in 14 layouts the pack does not have, `backend/tools/new_layouts.py` (T05, 23 Dec) | The first reader could read none of them fully. After general fixes made on set A only, it read 24 of 36 in the unseen set B, sent 12 to an officer and got none wrong. Set B then showed missing label words; it is now 35 of 36 but no longer unseen. Both sets were drawn by the author of the reader, so real documents may still differ more |
| D29 | The printed total is compared with the lines before any discount, tax or advance (T05, 23 Dec) | Otherwise an ordinary discount looks like a tampered total. If no such figure is printed, an officer looks |
| D30 | Titles such as Mr and Smt are left out of the patient's name (T05, 23 Dec) | The core record has none, and the difference raised a false name mismatch |
| D31 | Decisions on one claim reach the core in order: a newer one waits while an older one is being sent, and an older one not yet sent is dropped (T09, 24 Dec) | Otherwise a retry of the old decision could arrive last and win |
| D32 | An error code we do not know is retried when it comes with HTTP 5xx, and refused otherwise (T09, 24 Dec) | The core sends every fault as 500. Repeating is safe because the `RequestId` stays the same |
| D33 | The `RequestId` is built from our internal claim ID, not the claim number (T09, 24 Dec) | After a database reset the same claim number is a new decision, and must not get the old answer back |
| D34 | Sarvam AI is the main LLM provider and Bedrock the alternative, chosen by one setting. Replaces D3 (24 Dec) | AWS refused every model on our new account, from two vendors, with no date for a fix. Sarvam says it runs in India, but its API cannot prove it, so only synthetic claims go there for now |
| D35 | Pages are straightened before the LLM sees them, and it gets 40 s to answer (T05, 25 Dec) | At a tilt of about one degree it copied amounts one row off. Replies took from 3 to 56 s, and a claim should be ready within 60 |
| D36 | A claim waits at most 90 s for the core, whatever its source. Replaces the 30 minutes for uploads (T06, 25 Dec) | An officer gets the claim as `query` and can process it again. One rule is simpler than two |
| D37 | A bad file does not stop a claim, but its result becomes `query` (T06, 25 Dec) | The missing page might be the one that matters |
| D38 | Sessions are a signed cookie for 12 hours, with no session table. The signature covers the password hash (T11, 25 Dec) | Nothing to store or clean up, and a new password ends old sessions. Signing out only removes the cookie from that browser |
| D39 | Officers are created with `python -m app.users`, which prints a random password once (T11, 25 Dec) | No password is ever in git or in the settings |
| D40 | "Process again" uses the stored files if all were fetched, and downloads otherwise (T11, 25 Dec) | Links to claim files may expire |
| D41 | A scan is turned upright on screen by quarter turns only, together with its highlight (T11, 25 Dec) | The officer sees the real photo, and a box cannot drift from its words |
| D42 | Pack claims are seeded as already seen, with a date before any claim we can be sent. Sent later under their own number they are judged as usual (T13, 25 Dec) | A new claim that reuses a pack bill is flagged, and all pack claims keep their answers in any order |
| D43 | Caddy gets the certificate on the server itself; no tunnel or CDN in front (T13, 25 Dec) | Claim data would otherwise pass through servers outside India |
| D44 | An override is stored with the officer's decision, not as a new adjudication row (T12, 25 Dec) | The test hook and the claim view read the newest adjudication, so the copilot's own result would be hidden |
| D45 | An officer's decision on a test claim goes to the core only with `EVAL_AUTO_SUBMIT_TO_CORE=true`. No claim is ever sent without an officer (T12, 25 Dec) | The core has no undo, and an officer approves everything |
| D46 | Only the officer who decided a claim, or an admin, can change the decision (T12, 25 Dec) | Two officers must not undo each other's work |
| D47 | An override may not pay more than was billed, unless no bill could be read (T12, 25 Dec) | Stops typing mistakes. If the bill was misread, process it again or send it back |
| D48 | Each version of the rules is a whole file, chosen by admission date (T14, 25 Dec) | An old claim gives the same result whenever it is worked out |
| D49 | Co-pay percentages are added, then limited to 30%, as in the client's example. Replaces D12 (T14, 25 Dec) | Only one co-pay ever applied before, so no 2026 claim changes |
| D50 | "Day care" in the summary makes it a day-care claim, as the client wrote, even if the stay passed midnight. With two or more nights an officer looks (T14, 25 Dec) | Under 24 hours can pass midnight once, not twice |
| D51 | The 15% cites clause 1.2, and the reason says what it is for (T14, 25 Dec) | The policies have no clause for it, and we never make one up |
| D52 | "Take it from the hospital" means what an officer last said about the hospital named on the bill (T14, 25 Dec) | We were given no list of network hospitals |
| D53 | An unknown network sends a 2027 claim to an officer (T14, 25 Dec) | 15% must not be guessed |
| D54 | The queue takes jobs of the claim that came first (T13, 25 Dec) | With 20 claims sent at once, even the first was ready only after 165 s |
| D55 | Set E of made-up claims was scored before any change to the reader, and the result is published as it is (T10, 26 Dec) | Every other set was used to improve the reader. A failing layout is a finding, not a reason to redraw it |
| D56 | Items are matched by known words when the name is not listed, only if every word is known and all groups named are paid the same way (26 Dec) | Lists of full names never end. A mixed name such as `Pharmacy and gloves` still goes to an officer |
| D57 | A bill or summary without a readable patient name goes to an officer, even if another page shows the name (26 Dec) | Otherwise a summary of someone else passes when its name is not read |
| D58 | A room rate printed nowhere is not worked out from rent and dates by the reader (26 Dec) | Hospitals count days differently, and a wrong rate changes the payment. |
| D59 | `CORE_SUBMIT_ENABLED=false` keeps all decisions on our side, uploads included. The live site uses it (T13, 26 Dec) | The README gives a public login, and the core has no undo. Decisions already queued when it is switched off are still sent |
| D60 | A suggested item type never settles a claim: the amount uses it, but an officer checks it (T08, 26 Dec) | A wrong type pays a wrong amount, and the name on the bill is untrusted text |
| D61 | Explanations are a separate step after the claim is ready, last in the queue (T08, 26 Dec) | The tests wait for `ready`, and the officer has the reasons from the rules either way |

Add new rows here with the date and the task.

## Open questions

Ask the organisers if there is a channel. Until then use the default.

| # | Question | Default | If wrong |
|---|---|---|---|
| Q2 | When does a small deduction become `partial`? | payable/billed ≥ 0.95 is `approve`. Gold allows any cut-off from about 0.91 to 0.98 | Wrong decision on claims in the gap; amount unaffected |
| Q3 | Payable amount for a waiting-period reject? | 0, citing only 3.1 or 3.2 | Rejects scored wrong |
| Q4 | Fraud flag on a claim that would be rejected? | `query`, payable 0 | Rare |
| Q5 | Does "within 30 days" include day 30? | Days 0 to 29 are excluded; day 30 is covered | One-day boundary |
| Q6 | How long do the tests wait for `ready`? | Aim for under 60 s | Late claims may count as failures |
| Q7 | Is `fields.discharge_date` the printed or derived date on `impossible_dates`? | Derived, as gold CLM016 has | One field on those claims |
| Q8 | Might hidden claims reuse pack claims under new IDs without meaning fraud? | Assume not | False `duplicate_bill` flags. Setting `SEED_PACK=false` turns this off |
| Q9 | Which age applies for co-pay: the core's, or from DOB? | The core's `Age`. Compare the two after the policy fetch | Smart Health members near 61 |

## Not verified yet

- SOAP responses for `SubmitClaimDecision` and `GetClaimStatus`. `Login` and `GetPolicy` worked on 23 Dec; samples are in `fixtures/core_samples/`.
- Any `reject` against an official answer: gold has none. With real start dates nine pack claims are rejected under 3.2, and none of the gold claims is.
- Five of the seven fraud labels. Gold confirms only CLM008 and CLM016.
- The LLM with many claims arriving at once.
- Sarvam: where a single request runs is not documented. India-only processing and retention are asked for in writing, with no answer yet.
- Bedrock: our account is blocked for all models.

## Walkthrough notes

See [DEMO.md](DEMO.md).
