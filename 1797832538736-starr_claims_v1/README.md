# Starr Health claims pack (India AI Open, Round 2, FDE Scale)

- claims/CLMxxx/: 60 claim files as received: scanned PDFs and phone photos (bills, discharge summaries, handwritten prescriptions, member ID cards, lab reports). File names say nothing about the content. Some claims have duplicated pages; some documents are inconsistent or tampered.
- claims_index.json: claim id, policy number and files for each claim.
- policies/: the three policy wordings (Starr Smart Health, Starr Family Floater, Starr Senior Care). Cite clause numbers.
- gold_set_20.json: expected decision (approve, partial, reject, query), payable amount and reason for the first 20 claims.

Member details (plan, age, sum insured, first policy start date) live in the core system: a SOAP service at the URL in the brief. Log in with username `sandbox`, password `starr-sandbox`. Sessions expire; responses take 2 to 6 seconds.
Decisions: approve = pay in full, partial = pay less than billed, reject = nothing payable, query = send back to an officer (inconsistent or suspicious documents).
