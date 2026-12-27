"""Runs steps from the queue: leases, renewals, retries, timing and audit."""

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.audit.log import record
from app.jobs import queue
from app.jobs.queue import LeasedJob, LeaseLost

log = logging.getLogger(__name__)


class PermanentError(Exception):
    """Trying again cannot help."""


@dataclass(frozen=True)
class Done:
    """Result of a step's slow work. `save` writes it, inside the transaction that ends the job."""

    save: Callable[[Session], None]
    cost_inr: Decimal = Decimal(0)


def _nothing(_session: Session, _job: LeasedJob, _error: str) -> None:
    return None


@dataclass(frozen=True)
class Step:
    """`run` may be called again after a crash, so it must write nothing itself."""

    run: Callable[[LeasedJob], Done]
    on_failure: Callable[[Session, LeasedJob, str], None] = _nothing
    """Called once, in the same transaction, when the job is given up."""
    timeout_seconds: float = 300
    """After this the lease is no longer renewed, so a stuck step is retried elsewhere."""


class Runner:
    def __init__(
        self, engine: Engine, steps: Mapping[str, Step], *, lease_seconds: float = 30
    ) -> None:
        self.engine, self.steps, self.lease_seconds = engine, steps, lease_seconds

    def run_one(self) -> bool:
        """Do one job. False if there was nothing to do."""
        names = list(self.steps)
        if not names:
            return False
        with Session(self.engine) as session, session.begin():
            dead = queue.lease_exhausted(session, names, self.lease_seconds)
            job = None if dead else queue.lease_next(session, names, self.lease_seconds)
        if dead:
            self._give_up(dead, "The worker stopped during the last attempt.")
            return True
        if job is None:
            return False
        try:
            self._run(job)
        except LeaseLost:
            log.warning("job %s: lease lost, result dropped", job.id)
        return True

    def _run(self, job: LeasedJob) -> None:
        step = self.steps[job.step]
        started = time.monotonic()
        try:
            with _Renewal(self.engine, job, self.lease_seconds, step.timeout_seconds):
                done = step.run(job)
            duration_ms = round((time.monotonic() - started) * 1000)
            with Session(self.engine) as session, session.begin():
                # Finishing first locks the job row, so a worker that lost it writes nothing.
                queue.finish(session, job, duration_ms=duration_ms, cost_inr=done.cost_inr)
                done.save(session)
                if job.claim_id:
                    after = {"step": job.step, "attempt": job.attempt, "duration_ms": duration_ms}
                    record(session, "step.completed", claim_id=job.claim_id, after=after)
        except LeaseLost:
            raise
        except Exception as exc:
            # The message may quote a document, so it goes to the database and not to the log.
            log.warning(
                "job %s step %s claim %s attempt %s failed: %s",
                job.id, job.step, job.claim_id, job.attempt, type(exc).__name__,
            )  # fmt: skip
            error = f"{type(exc).__name__}: {exc}"[:500].replace("\0", "")
            if isinstance(exc, PermanentError) or job.attempt >= job.max_attempts:
                self._give_up(job, error)
            else:
                with Session(self.engine) as session, session.begin():
                    delay = queue.backoff_seconds(job.attempt)
                    queue.retry(session, job, error, delay_seconds=delay)

    def _give_up(self, job: LeasedJob, error: str) -> None:
        with Session(self.engine) as session, session.begin():
            queue.fail(session, job, error)
            self.steps[job.step].on_failure(session, job, error)
            if job.claim_id:
                after = {"step": job.step, "attempt": job.attempt, "error": error}
                record(session, "step.failed", claim_id=job.claim_id, after=after)


class _Renewal:
    """Keeps the lease alive from a second thread while a step runs."""

    def __init__(self, engine: Engine, job: LeasedJob, lease: float, timeout: float) -> None:
        self._engine, self._job, self._lease = engine, job, lease
        self._deadline = time.monotonic() + timeout
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"renew-{job.id}", daemon=True)

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(self._lease / 3) and time.monotonic() < self._deadline:
            try:
                with Session(self._engine) as session, session.begin():
                    queue.renew(session, self._job, self._lease)
            except LeaseLost:
                return
            except SQLAlchemyError:
                log.warning("job %s: could not renew the lease", self._job.id)
