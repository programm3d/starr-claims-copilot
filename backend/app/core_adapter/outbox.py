"""Sends officers' decisions to the core: each one once, and in order.

The decision, its submission row and the job are saved in one transaction by `queue_decision`.
The request ID never changes, so whatever happens after that, repeating the call is safe.
"""

from uuid import UUID, uuid5

from sqlalchemy import Engine, Select, select
from sqlalchemy.orm import Session

from app.audit.log import SYSTEM, record
from app.core_adapter.client import CoreClient
from app.core_adapter.faults import CoreRefused
from app.db.models import (
    AdjudicationRow,
    Claim,
    CoreSubmission,
    OfficerAction,
    OfficerDecision,
    SubmissionState,
)
from app.domain.models import ClaimType, Decision
from app.jobs import queue
from app.jobs.queue import LeasedJob
from app.jobs.runner import Done, PermanentError, Step

SUBMIT, CONFIRM = "core.submit", "core.confirm"
NAMESPACE = UUID("8c0f5b0e-6d0c-4c55-9a53-0f1a7c3b2d11")
"""Never change this: it would give decisions already sent a new request ID."""
SUBMIT_ATTEMPTS = 10
"""Of the job, each with its own retries. Together they outlast an outage of about 10 minutes."""
CONFIRM_FIRST_SECONDS = 5


class EarlierDecisionInFlight(Exception):
    """An older decision on this claim is being sent. Try again once its outcome is known."""


class CannotRetry(Exception):
    """Only the latest decision can be sent again, and only after it failed."""


def request_id(claim_id: UUID, version: int) -> UUID:
    return uuid5(NAMESPACE, f"{claim_id}:{version}")


def queue_decision(session: Session, decision: OfficerDecision) -> CoreSubmission:
    """Call in the transaction that saves the decision."""
    session.flush()
    submission = CoreSubmission(
        decision_id=decision.id, request_id=request_id(decision.claim_id, decision.version)
    )
    session.add(submission)
    session.flush()
    _enqueue(session, submission, decision.claim_id)
    return submission


def retry_failed(session: Session, submission_id: UUID, *, actor: str) -> None:
    """The Retry button. Same request ID, so nothing is submitted twice."""
    submission, decision, claim = locked(session, submission_id)
    if submission.state is not SubmissionState.FAILED or has_newer(session, decision):
        raise CannotRetry
    submission.state = SubmissionState.PENDING
    _enqueue(session, submission, claim.id)
    after = {"decision_version": decision.version}
    record(session, "core.retry_requested", actor=actor, claim_id=claim.id, after=after)


def _enqueue(session: Session, submission: CoreSubmission, claim_id: UUID) -> None:
    queue.enqueue(
        session,
        SUBMIT,
        claim_id=claim_id,
        payload={"submission_id": str(submission.id)},
        max_attempts=SUBMIT_ATTEMPTS,
    )


def locked(session: Session, submission_id: UUID) -> tuple[CoreSubmission, OfficerDecision, Claim]:
    """Locks the claim first, so two decisions on it cannot pass each other."""
    claim = session.scalars(
        select(Claim)
        .join(OfficerDecision, OfficerDecision.claim_id == Claim.id)
        .join(CoreSubmission, CoreSubmission.decision_id == OfficerDecision.id)
        .where(CoreSubmission.id == submission_id)
        .with_for_update(of=Claim)
    ).one()
    submission = session.get_one(CoreSubmission, submission_id, populate_existing=True)
    return submission, session.get_one(OfficerDecision, submission.decision_id), claim


def _others(decision: OfficerDecision) -> Select[CoreSubmission]:
    return (
        select(CoreSubmission)
        .join(OfficerDecision, OfficerDecision.id == CoreSubmission.decision_id)
        .where(OfficerDecision.claim_id == decision.claim_id)
    )


def has_newer(session: Session, decision: OfficerDecision) -> bool:
    newer = _others(decision).where(OfficerDecision.version > decision.version).limit(1)
    return session.scalar(newer) is not None


def remarks(
    decision: Decision, clauses: list[str], *, changed: bool = False, day_care: bool = False
) -> str:
    """Short, and without anything medical. The clauses explain only what the rules worked out."""
    parts = ["Provisional amount, query open."] if decision is Decision.QUERY else []
    if day_care:
        parts.append("Day-care claim.")
    if changed:
        parts.append("Amount or decision changed by an officer.")
    elif clauses:
        parts.append(f"Policy clauses: {', '.join(clauses)}.")
    return " ".join(parts) or "Officer decision."


def submit_step(engine: Engine, client: CoreClient) -> Step:
    def run(job: LeasedJob) -> Done:
        submission_id = UUID(job.payload["submission_id"])
        # "sending" is saved before the call. After a crash it says the core may have the decision.
        with Session(engine, expire_on_commit=False) as session, session.begin():
            submission, decision, claim = locked(session, submission_id)
            if has_newer(session, decision):
                return Done(lambda s: _replaced(s, submission_id))
            in_flight = _others(decision).where(
                OfficerDecision.version < decision.version,
                CoreSubmission.state == SubmissionState.SENDING,
            )
            if session.scalar(in_flight.limit(1)) is not None:
                raise EarlierDecisionInFlight
            made = session.get_one(AdjudicationRow, decision.adjudication_id)
            day_care = made.trace.get("claim_type") == ClaimType.DAYCARE
            submission.state = SubmissionState.SENDING
            submission.attempts += 1
        try:
            reference = client.submit_decision(
                claim_id=claim.external_id,
                decision=decision.decision,
                payable=decision.payable,
                remarks=remarks(
                    decision.decision,
                    made.clauses,
                    changed=decision.action is OfficerAction.OVERRIDE,
                    day_care=day_care,
                ),
                request_id=submission.request_id,
            )
        except CoreRefused as exc:
            raise PermanentError(str(exc)) from None

        def save(session: Session) -> None:
            row, decided, _ = locked(session, submission_id)
            row.state, row.reference_number = SubmissionState.SUBMITTED, reference
            row.last_error = None
            after = {
                "reference_number": reference,
                "request_id": str(row.request_id),
                "decision_version": decided.version,
                "decision": decided.decision.value,
                "payable": decided.payable,
            }
            record(session, "core.submitted", actor=SYSTEM, claim_id=claim.id, after=after)
            enqueue_confirm(session, submission_id, CONFIRM_FIRST_SECONDS)

        return Done(save)

    def on_failure(session: Session, job: LeasedJob, error: str) -> None:
        # The runner audits this as step.failed, with the same error.
        row, _, _ = locked(session, UUID(job.payload["submission_id"]))
        row.state, row.last_error = SubmissionState.FAILED, error

    return Step(run, on_failure)


def _replaced(session: Session, submission_id: UUID) -> None:
    row, decision, claim = locked(session, submission_id)
    row.state = SubmissionState.FAILED
    row.last_error = "Not sent: the officer has made a newer decision."
    after = {"decision_version": decision.version}
    record(session, "core.replaced", claim_id=claim.id, after=after)


def enqueue_confirm(session: Session, submission_id: UUID, delay_seconds: float) -> None:
    # Without claim_id: a check every 10 minutes would fill the claim's timeline.
    queue.enqueue(
        session,
        CONFIRM,
        payload={"submission_id": str(submission_id)},
        delay_seconds=delay_seconds,
        max_attempts=1,
    )
