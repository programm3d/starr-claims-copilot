# API

## Test hook (frozen)

Active only when `EVAL_HOOK_ENABLED=true`; otherwise 404. No authentication, since the brief does not describe any.

### `POST /api/eval/claims`

```json
{"claim_id": "CLM001", "policy_number": "STH2400074", "files": ["https://.../a.pdf", "https://.../b.jpg"], "network": true}
```

Returns straight away, with an absolute URL built from `PUBLIC_BASE_URL`:

```json
{"status_url": "https://host/api/eval/claims/7f3c.../status"}
```

Use status 200: the brief names no code, and 200 suits the most clients. Downloads happen in the worker, not in this request.

### `GET <status_url>`

```json
{
  "status": "ready",
  "result": {
    "decision": "partial",
    "payable_amount": 44145,
    "claim_type": "inpatient",
    "fields": {
      "patient_name": "Anita Das",
      "admission_date": "2026-10-14",
      "discharge_date": "2026-10-18",
      "diagnosis": "Typhoid fever",
      "total_billed": 68100
    },
    "fraud_flags": []
  }
}
```

- `status`: `queued`, `processing`, `ready` or `failed`. Before `ready`, `result` is `null`.
- `decision`: `approve`, `partial`, `reject` or `query`, lowercase.
- `claim_type`: `inpatient` or `daycare`. Added on 25 Dec at the client's request.
- Amounts are numbers, not strings. Dates are ISO strings. `fraud_flags` is always a list.
- All five `fields` keys are always present, `null` if unknown.
- Additions under `result` are limited to `policy_clauses` (list of clause IDs, same name as gold) and `lines` (per-line reasons). They let a reviewer see citations.
- `failed` is only for claims with no readable file. Anything readable ends `ready`, with `query` if unsure. On `failed`, add a top-level `error` string.

### Behaviour

- The status URL names the run, so an old URL keeps showing its own result.
- Same `claim_id` and same body sent again: return the existing status URL. If that run `failed`, start a new one.
- At most 40 files; more, or a missing field, gets 422.
- Same `claim_id` with different files: start a new run, keep the first `received_at`, and make the new run current. A reviewer may reuse IDs.
- One unreachable file out of several: retry, then continue with the rest and add a finding.
- `network` decides the 15% co-pay for admissions from 1 Jan 2027. An officer cannot change what was sent here.
- Eval claims appear in the workbench tagged `eval`. An officer can decide them, but that decision goes to the core only with `EVAL_AUTO_SUBMIT_TO_CORE=true`, and never with `CORE_SUBMIT_ENABLED=false`. Nothing is ever sent without an officer. The hook keeps showing the copilot's recommendation after a decision.

Contract tests must check the exact key names and types.

## Workbench API

Cookie login. JSON. Errors as `{"error": {"code", "message"}}`.

| Method and path | Purpose |
|---|---|
| `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/me` | Session |
| `POST /api/claims` | Multipart: `policy_number`, `files`, optional `network`. Returns the claim's `id` |
| `GET /api/claims?status=&include_decided=&decision=&flagged=&source=&mine=&q=&page=` | Queue, 50 a page, oldest first. Without a status it leaves out decided claims |
| `GET /api/claims/{id}` | Fields, lines, findings, adjudication, progress, core status |
| `GET /api/pages/{id}/image` | Page image |
| `POST /api/claims/next` | Take the oldest unassigned claim that is ready. `id` is null if there is none |
| `POST /api/claims/{id}/claim`, `DELETE /api/claims/{id}/claim` | Take a claim; put it back. Only its officer or an admin can put it back |
| `POST /api/claims/{id}/decision` | `{version, action: "approve"\|"override", decision, payable_amount, reason, line_overrides: [{line, payable}]}`. `line` counts the recommendation's lines from 0 |
| `POST /api/claims/{id}/core/retry` | Send a decision that failed to the core again |
| `POST /api/claims/{id}/reprocess` | Run again, with the stored files where we have them |
| `PUT /api/claims/{id}/network` | `{network: true\|false}`. Works the claim out again and keeps the answer for the hospital. Refused if the network came with the claim |
| `GET /api/claims/{id}/audit?download=` | Audit events, oldest first; `download=true` gives a file |
| `GET /api/overrides` | The last 200 overrides, newest first |
| `POST /api/claims/{id}/chat` | Question about this claim (bonus) |
| `GET /api/metrics?include_eval=` | Turnaround and quality numbers |
| `GET /healthz`, `GET /readyz` | Liveness; database, worker heartbeat and queue age |

Not built yet: chat (T15).

- Amounts in the workbench API are text, such as `"68100.00"`.
- `action: "approve"` accepts the copilot's recommendation, whatever it is.
- `version` guards against two officers deciding at once, and against accepting a recommendation that changed unseen. Every decision, new run and new recommendation raises it; a stale version gets 409.
- `override` without a reason of at least 10 characters gets 422. So does paying a claim that has a fraud flag.
- `approve` takes no decision, amount or lines. `override` needs both a decision and an amount in whole rupees: 0 for `reject`, more than 0 for `approve` and `partial`, and never more than billed.
- A decided claim can only be changed by an `override` from the officer who decided it or an admin; others get 403.
