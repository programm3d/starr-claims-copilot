# SOAP core adapter

10 points: sessions, retries, idempotency.

## Contract

From the service's landing page plus calls made without logging in on 23 Dec 2026. There is no WSDL (`?wsdl` returns the landing page).

- `POST {CORE_BASE_URL}/core`, SOAP 1.1, `Content-Type: text/xml; charset=utf-8`
- `SOAPAction: "http://starrhealth.example/core/v1/{Operation}"`
- Namespace `http://starrhealth.example/core/v1`

| Operation | Input | Output |
|---|---|---|
| `Login` | Username, Password | SessionToken |
| `GetPolicy` | SessionToken, PolicyNumber | PolicyNumber, Plan, MemberName, Age, Gender, DateOfBirth, SumInsured, FirstPolicyStartDate |
| `SubmitClaimDecision` | SessionToken, ClaimId, Decision, PayableAmount, Remarks, RequestId | ReferenceNumber, Status |
| `GetClaimStatus` | SessionToken, ClaimId | Status, ReferenceNumber, PayableAmount |

`Plan` is a short code: `SMART`, `FAMILY` or `SENIOR`. Map it with `Ruleset.plan_for_core_code`.

`Decision` is `APPROVE`, `PARTIAL`, `REJECT` or `QUERY`. Responses take 2 to 6 seconds. Sessions last 5 minutes or 25 calls.

Fault as received:

```xml
<soapenv:Fault><faultcode>soapenv:Client</faultcode>
<faultstring>Core system busy, retry later</faultstring>
<detail><core:ErrorCode>SYSTEM_BUSY</core:ErrorCode></detail></soapenv:Fault>
```

**Not yet seen:** successful response bodies. Run `scripts/fetch_policies.py` to save real `GetPolicy` samples in `fixtures/core_samples/`, then build the fake core from them. `SubmitClaimDecision` and `GetClaimStatus` formats, and what `GetClaimStatus` returns for an unknown claim, stay unknown until a human approves a test submission.

## Faults

Read the fault from the body. `faultcode` says `Client` even for a busy server, so decide on `ErrorCode`.

| ErrorCode | HTTP seen | Action |
|---|---|---|
| `SESSION_EXPIRED` | 500 | Log in again, repeat the call at once with the same `RequestId`. If it expires again, retry as busy. Also returned for a bad token |
| `SYSTEM_BUSY` | 500 | Back off with jitter: 0.5 s doubling to 8 s, up to 8 tries |
| `POLICY_NOT_FOUND` | not seen | Do not retry. Finding, and `query` |
| `INVALID_REQUEST` | 400 | Do not retry. Alert; it is our bug |
| `NOT_FOUND` | 404 | Wrong path. Configuration error |
| Any other code | 5xx | Retry as busy. With another status, do not retry |
| Redirect | 3xx | Do not follow or retry. Configuration error |
| Timeout, connection error, non-XML 5xx, unreadable 200 | | Retry as busy. Timeout 15 s |

`SYSTEM_BUSY` is common: it came back on 2 of our first 3 well-formed calls to `/core`.

## Sessions

- One shared session per worker process, behind a lock, so many threads do not all log in at once.
- Renew before the limits: at 4 minutes or 22 calls. Still handle expiry.
- Keep the token in memory only. Never log it or the password.
- Cache `GetPolicy` for 24 hours, with a manual refresh.

## Pushing decisions

`SubmitClaimDecision` **without a `RequestId` creates a new submission every time**, so:

1. The officer's decision and a `core_submissions` row are saved in one transaction.
2. `request_id = uuid5(NAMESPACE, f"{claim_id}:{decision_version}")`, saved before the first call and never changed on retry.
3. The worker sends it. After a timeout the result is unknown: retry with the **same** `RequestId`.
4. Save `ReferenceNumber`, state `submitted`.
5. A changed decision is a new version, so a new `RequestId`. It waits while an older decision on the claim is `sending`. An older one that was not sent yet is dropped (`failed`, no Retry).
6. The job is tried 10 times, each with the retries above, before it becomes `failed`.

States: `pending → sending → submitted → confirmed`, or `failed` (after retries, with a Retry button) or `mismatch`.

`PayableAmount` for `QUERY`: send the provisional amount and say "provisional" in `Remarks`. Remarks are short, with no medical detail. They say when it is a day-care claim. For an override they say that an officer changed the result, and cite no clauses, because those explain only what the rules worked out.

## Reconciling

After submitting, and every 10 minutes while it is unconfirmed, call `GetClaimStatus` and compare reference number and amount. Equal: `confirmed`. Different: `mismatch`, shown to an admin, never fixed automatically. Only the latest decision on a claim is compared, because the core reports one per claim.

## Tests (against `backend/tests/fake_core`)

The fake core supports latency, busy rate, expiry by calls and time, and "processed but the response was lost".

- Expiry in the middle of a run is invisible to the caller.
- 50% busy: all calls still succeed.
- Response lost after processing: exactly one submission exists.
- Worker killed between saving and sending: sent once after restart.
- Two workers: one submission.
- A name containing `&` and `<` survives.
