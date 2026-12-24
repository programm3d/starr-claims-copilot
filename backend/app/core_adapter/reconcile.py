"""Asks the core what it holds, and compares it with what we sent. Never corrects anything."""

import logging
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.audit.log import record
from app.core_adapter.client import CoreClaimStatus, CoreClient
from app.core_adapter.faults import CoreError
from app.core_adapter.outbox import (
    CONFIRM,
    SUBMIT,
    enqueue_confirm,
    has_newer,
    locked,
    submit_step,
)
from app.db.models import SubmissionState
from app.jobs.queue import LeasedJob
from app.jobs.runner import Done, Step

log = logging.getLogger(__name__)
CHECK_AGAIN_SECONDS = 600


def core_steps(engine: Engine, client: CoreClient) -> dict[str, Step]:
    return {SUBMIT: submit_step(engine, client), CONFIRM: confirm_step(engine, client)}


def confirm_step(engine: Engine, client: CoreClient) -> Step:
    def run(job: LeasedJob) -> Done:
        submission_id = UUID(job.payload["submission_id"])
        with Session(engine) as session, session.begin():
            claim_number = locked(session, submission_id)[2].external_id
        try:
            found = client.claim_status(claim_number)
        except CoreError as exc:
            error = f"Not confirmed yet: {exc}"
            return Done(lambda s: _check_later(s, submission_id, error))
        return Done(lambda s: _compare(s, submission_id, found))

    def on_failure(session: Session, job: LeasedJob, error: str) -> None:
        _check_later(session, UUID(job.payload["submission_id"]), error)

    return Step(run, on_failure)


def _check_later(session: Session, submission_id: UUID, error: str) -> None:
    row, decision, _ = locked(session, submission_id)
    # The core reports one decision per claim, so only the latest can be compared.
    if row.state is SubmissionState.SUBMITTED and not has_newer(session, decision):
        row.last_error = error
        enqueue_confirm(session, submission_id, CHECK_AGAIN_SECONDS)


def _compare(session: Session, submission_id: UUID, found: CoreClaimStatus) -> None:
    row, decision, claim = locked(session, submission_id)
    if row.state is not SubmissionState.SUBMITTED or has_newer(session, decision):
        return
    if not found.reference_number or found.payable is None:
        _check_later(session, submission_id, "Not confirmed yet: the core gave no amount.")
        return
    ours = {"reference_number": row.reference_number, "payable": str(decision.payable)}
    core = {"reference_number": found.reference_number, "payable": str(found.payable)}
    same = found.reference_number == row.reference_number and found.payable == decision.payable
    row.state = SubmissionState.CONFIRMED if same else SubmissionState.MISMATCH
    row.last_error = None if same else "The core holds a different reference number or amount."
    if not same:
        log.error("claim %s: the core's record differs from ours", claim.id)
    record(
        session,
        "core.confirmed" if same else "core.mismatch",
        claim_id=claim.id,
        before=ours,
        after=core | {"status": found.status},
    )
