# Change request (M7)

12 points: shipped in time, evals updated. It unlocked in the portal on **23 Dec 2026, 10:00 AM**.

## Text from the portal

> **NOT YET PASTED.** Human: paste it here word for word. Agents: do not guess it.

We know only what the brief says: a new claim type and a new co-pay rule.

## Preparing without guessing

- `claims.claim_type` exists from the first migration, default `inpatient`.
- Co-pay rules are a list in `plans.yaml`: conditions, percentage, clause, effective dates.
- Rulesets are versioned. Each adjudication stores the version it used, so old claims can be explained later.
- `network` from the test hook is stored and passed to the rules engine, which ignores it today.

## Once the text is here

1. Write the spec below: the rule, where it sits in the order of operations, how it combines with existing co-pay, its effective date, and the clause to cite.
2. List what is unclear and the reading chosen, in DECISIONS.
3. Add eval cases **before** changing code: applies, does not apply, boundary, combined with room rent, combined with cataract.
4. Implement as a new `ruleset_version`. Check whether extraction needs new documents or fields, and whether the test hook signals the new type.
5. Old gold must still be 20/20, unless the change says otherwise.
6. Run `make eval` before and after, and save both reports.
7. Update `CHANGELOG.md` and the workbench labels, deploy, run the `hook` suite.
8. Record received and shipped times, for the walkthrough.

## Spec

_To be written._
