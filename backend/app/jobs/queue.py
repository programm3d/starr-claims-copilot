"""Job queue in Postgres.

Every function works inside the caller's transaction, so a step's results, its audit events,
the next job and "this job is done" are saved together or not at all.

A worker holds a job through a lease. If the worker dies the lease runs out and another worker
takes the job. If the first one was only slow, its lease value no longer matches and `finish`
raises LeaseLost, which rolls back everything it was about to write.
"""

import random
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CursorResult, Update, and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Job, JobState, Run

MAX_BACKOFF_SECONDS = 60.0


class LeaseLost(Exception):
    """Another worker has this job now."""


@dataclass(frozen=True)
class LeasedJob:
    id: int
    lease: UUID
    step: str
    claim_id: UUID | None
    run_id: UUID | None
    payload: Mapping[str, Any]
    attempt: int
    max_attempts: int


def _seconds(value: float) -> Any:
    return func.make_interval(0, 0, 0, 0, 0, 0, value)


def enqueue(
    session: Session,
    step: str,
    *,
    claim_id: UUID | None = None,
    run_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
    delay_seconds: float = 0,
    max_attempts: int = 5,
) -> bool:
    """False if a job with this dedupe_key already exists."""
    statement = (
        insert(Job)
        .values(
            step=step,
            claim_id=claim_id,
            run_id=run_id,
            payload=payload or {},
            dedupe_key=dedupe_key,
            max_attempts=max_attempts,
            run_after=func.now() + _seconds(delay_seconds),
        )
        .on_conflict_do_nothing(index_elements=[Job.dedupe_key])
        .returning(Job.id)
    )
    return session.scalar(statement) is not None


LAST = ("explain",)
"""Steps that nobody waits for."""


def lease_next(session: Session, steps: list[str], lease_seconds: float) -> LeasedJob | None:
    """Take a due job, or one whose worker stopped renewing its lease.

    From the claim that came first: otherwise a batch is read page by page for everyone, and even
    its first claim is ready only at the end. Steps in `LAST` come after all others.
    """
    due = and_(Job.state == JobState.QUEUED, Job.run_after <= func.now())
    abandoned = and_(
        Job.state == JobState.RUNNING,
        Job.locked_until < func.now(),
        Job.attempts < Job.max_attempts,
    )
    came = select(Run.created_at).where(Run.id == Job.run_id).scalar_subquery()
    candidate = (
        select(Job.id)
        .where(Job.step.in_(steps), or_(due, abandoned))
        .order_by(Job.step.in_(LAST), func.coalesce(came, Job.created_at), Job.run_after, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    job = session.scalar(
        update(Job)
        .where(Job.id == candidate)
        .values(
            state=JobState.RUNNING,
            attempts=Job.attempts + 1,
            lease=uuid4(),
            locked_until=func.now() + _seconds(lease_seconds),
        )
        .returning(Job)
        .execution_options(synchronize_session=False)
    )
    return _leased(job) if job else None


def lease_exhausted(session: Session, steps: list[str], lease_seconds: float) -> LeasedJob | None:
    """Take a job whose worker died on its last allowed attempt, so the caller can `fail` it."""
    job = session.scalar(
        select(Job)
        .where(
            Job.step.in_(steps),
            Job.state == JobState.RUNNING,
            Job.locked_until < func.now(),
            Job.attempts >= Job.max_attempts,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None
    job.lease = uuid4()
    job.locked_until = session.scalar(select(func.now() + _seconds(lease_seconds)))
    session.flush()
    return _leased(job)


def _leased(job: Job) -> LeasedJob:
    assert job.lease is not None  # noqa: S101
    return LeasedJob(
        id=job.id,
        lease=job.lease,
        step=job.step,
        claim_id=job.claim_id,
        run_id=job.run_id,
        payload=job.payload,
        attempt=job.attempts,
        max_attempts=job.max_attempts,
    )


def _mine(job: LeasedJob) -> Update:
    return (
        update(Job)
        .where(Job.id == job.id, Job.lease == job.lease, Job.state == JobState.RUNNING)
        .execution_options(synchronize_session=False)
    )


def _apply(session: Session, statement: Update) -> None:
    result = session.execute(statement)
    assert isinstance(result, CursorResult)  # noqa: S101
    if result.rowcount != 1:
        raise LeaseLost


def renew(session: Session, job: LeasedJob, lease_seconds: float) -> None:
    _apply(session, _mine(job).values(locked_until=func.now() + _seconds(lease_seconds)))


def finish(session: Session, job: LeasedJob, *, duration_ms: int, cost_inr: Decimal) -> None:
    _apply(
        session,
        _mine(job).values(
            state=JobState.DONE,
            lease=None,
            locked_until=None,
            last_error=None,
            duration_ms=duration_ms,
            cost_inr=Job.cost_inr + cost_inr,
            finished_at=func.now(),
        ),
    )


def retry(session: Session, job: LeasedJob, error: str, *, delay_seconds: float) -> None:
    _apply(
        session,
        _mine(job).values(
            state=JobState.QUEUED,
            lease=None,
            locked_until=None,
            last_error=error,
            run_after=func.now() + _seconds(delay_seconds),
        ),
    )


def fail(session: Session, job: LeasedJob, error: str) -> None:
    _apply(
        session,
        _mine(job).values(
            state=JobState.FAILED,
            lease=None,
            locked_until=None,
            last_error=error,
            finished_at=func.now(),
        ),
    )


def backoff_seconds(attempt: int) -> float:
    """1, 2, 4, 8 ... seconds, give or take a quarter, so failures do not retry in step."""
    spread = random.uniform(0.75, 1.25)  # noqa: S311
    return min(MAX_BACKOFF_SECONDS, 2.0 ** (attempt - 1)) * spread


def oldest_waiting_seconds(session: Session) -> float:
    """How long the oldest due job has waited. 0 when nothing is waiting."""
    value = session.scalar(
        text(
            "SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(run_after)), 0)::float "
            "FROM jobs WHERE state = 'queued' AND run_after <= now()"
        )
    )
    return float(value or 0)
