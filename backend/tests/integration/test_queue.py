import subprocess
import sys
import threading
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from app.db.models import AuditEvent, Claim, ClaimStatus, Job, JobState, Run
from app.jobs import queue
from app.jobs.queue import LeasedJob, LeaseLost
from app.jobs.runner import Done, PermanentError, Runner, Step


def add(engine: Engine, claim: Claim | None = None, **kwargs: object) -> None:
    with Session(engine) as session, session.begin():
        queue.enqueue(session, "s", claim_id=claim.id if claim else None, **kwargs)  # type: ignore[arg-type]


def jobs(engine: Engine) -> list[Job]:
    with Session(engine) as session:
        return list(session.scalars(select(Job).order_by(Job.id)))


def lease(engine: Engine, seconds: float = 30) -> LeasedJob | None:
    with Session(engine) as session, session.begin():
        return queue.lease_next(session, ["s"], seconds)


def expire_leases(engine: Engine) -> None:
    past = func.now() - func.make_interval(0, 0, 0, 1)
    with engine.begin() as connection:
        connection.execute(
            update(Job).where(Job.state == JobState.RUNNING).values(locked_until=past)
        )


def make_due(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(update(Job).values(run_after=func.now()))


def nothing(_session: Session) -> None:
    return None


def succeed(_job: LeasedJob) -> Done:
    return Done(nothing)


def test_success_saves_result_audit_and_next_job_together(engine: Engine, claim: Claim) -> None:
    def run(job: LeasedJob) -> Done:
        def save(session: Session) -> None:
            session.execute(update(Claim).values(status=ClaimStatus.READY))
            queue.enqueue(session, "next", claim_id=job.claim_id)

        return Done(save, cost_inr=Decimal("1.25"))

    add(engine, claim)
    assert Runner(engine, {"s": Step(run)}).run_one()
    first, second = jobs(engine)
    assert (first.state, first.attempts, first.cost_inr) == (JobState.DONE, 1, Decimal("1.25"))
    assert first.duration_ms is not None and first.finished_at is not None
    assert (second.step, second.state) == ("next", JobState.QUEUED)
    with Session(engine) as session:
        event = session.scalars(select(AuditEvent)).one()
        assert (event.action, event.claim_id) == ("step.completed", claim.id)


def test_a_failed_save_leaves_nothing_behind(engine: Engine, claim: Claim) -> None:
    def save(session: Session) -> None:
        session.execute(update(Claim).values(status=ClaimStatus.READY))
        session.flush()
        raise ValueError("late failure")

    add(engine, claim)
    Runner(engine, {"s": Step(lambda _job: Done(save))}).run_one()
    (job,) = jobs(engine)
    assert (job.state, job.last_error) == (JobState.QUEUED, "ValueError: late failure")
    with Session(engine) as session:
        assert session.scalars(select(Claim.status)).one() is ClaimStatus.QUEUED
        assert session.scalars(select(AuditEvent)).all() == []


def test_empty_queue_and_other_steps_are_left_alone(engine: Engine) -> None:
    assert not Runner(engine, {"s": Step(succeed)}).run_one()
    add(engine)
    assert not Runner(engine, {"other": Step(succeed)}).run_one()
    assert not Runner(engine, {}).run_one()


def test_dedupe_key_and_delay(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        assert queue.enqueue(session, "s", dedupe_key="k")
        assert not queue.enqueue(session, "s", dedupe_key="k")
        assert queue.enqueue(session, "s", delay_seconds=60)
    assert lease(engine) is not None
    assert lease(engine) is None


def test_the_claim_that_came_first_is_finished_first(engine: Engine, claim: Claim) -> None:
    """Not one step for every claim, then the next step for every claim."""
    done: list[str] = []

    def step(name: str, following: str | None) -> Step:
        def save(session: Session, job: LeasedJob) -> None:
            if following:
                queue.enqueue(session, following, claim_id=job.claim_id, run_id=job.run_id)

        def run(job: LeasedJob) -> Done:
            assert job.run_id
            done.append(f"{name}{numbers[job.run_id]}")
            return Done(lambda session: save(session, job))

        return Step(run)

    runs = [Run(claim_id=claim.id, number=n, request_hash=str(n)) for n in (1, 2, 3)]
    with Session(engine, expire_on_commit=False) as session, session.begin():
        for run in runs:
            run.created_at = func.now() - func.make_interval(0, 0, 0, 0, 0, 10 - run.number)
        session.add_all(runs)
        session.flush()
        for run in reversed(runs):  # the order of the runs counts, not of the jobs
            queue.enqueue(session, "a", claim_id=claim.id, run_id=run.id)
    numbers = {run.id: run.number for run in runs}
    add(engine, claim)  # without a run: by its own time, so last here
    steps = {"a": step("a", "b"), "b": step("b", None), "s": Step(succeed)}
    runner = Runner(engine, steps)
    while runner.run_one():
        pass
    assert done == ["a1", "b1", "a2", "b2", "a3", "b3"]


def test_a_retry_that_waits_does_not_block_later_claims(engine: Engine, claim: Claim) -> None:
    runs = [Run(claim_id=claim.id, number=n, request_hash=str(n)) for n in (1, 2)]
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all(runs)
        session.flush()
        queue.enqueue(session, "s", run_id=runs[0].id, delay_seconds=60)
        queue.enqueue(session, "s", run_id=runs[1].id)
    job = lease(engine)
    assert job and job.run_id == runs[1].id


# Retries


def test_retries_with_backoff_then_gives_up_once(engine: Engine, claim: Claim) -> None:
    given_up: list[str] = []

    def explode(_job: LeasedJob) -> Done:
        raise ValueError("no")

    def on_failure(session: Session, _job: LeasedJob, error: str) -> None:
        given_up.append(error)
        session.execute(update(Claim).values(status=ClaimStatus.FAILED))

    runner = Runner(engine, {"s": Step(explode, on_failure)})
    add(engine, claim, max_attempts=3)
    for attempt in (1, 2):
        assert runner.run_one()
        (job,) = jobs(engine)
        assert (job.state, job.attempts) == (JobState.QUEUED, attempt)
        assert not runner.run_one()  # waiting for the backoff
        make_due(engine)
    assert runner.run_one()
    (job,) = jobs(engine)
    assert (job.state, job.attempts, given_up) == (JobState.FAILED, 3, ["ValueError: no"])
    make_due(engine)
    assert not runner.run_one()
    with Session(engine) as session:
        assert session.scalars(select(Claim.status)).one() is ClaimStatus.FAILED
        assert session.scalars(select(AuditEvent.action)).all() == ["step.failed"]


def test_permanent_errors_are_not_retried(engine: Engine) -> None:
    def refuse(_job: LeasedJob) -> Done:
        raise PermanentError("bad file")

    add(engine)
    Runner(engine, {"s": Step(refuse)}).run_one()
    assert [(j.state, j.attempts) for j in jobs(engine)] == [(JobState.FAILED, 1)]


@pytest.mark.parametrize(("attempt", "low", "high"), [(1, 0.75, 1.25), (4, 6, 10), (20, 45, 75)])
def test_backoff(attempt: int, low: float, high: float) -> None:
    assert all(low <= queue.backoff_seconds(attempt) <= high for _ in range(50))


# Crashes and leases


def test_job_of_a_killed_worker_is_finished_by_another(engine: Engine, claim: Claim) -> None:
    add(engine, claim)
    url = engine.url.render_as_string(hide_password=False)
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "tests.integration.crash_worker", url, "2"],
        stdout=subprocess.PIPE,
        text=True,
        cwd=Path(__file__).parents[2],
    )
    assert process.stdout is not None
    assert process.stdout.readline() == "started\n"
    runner = Runner(engine, {"s": Step(succeed)})
    time.sleep(2.5)
    assert not runner.run_one()  # still renewed after the first lease would have ended
    process.kill()
    process.wait()
    deadline = time.monotonic() + 10
    while not runner.run_one():
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert [(j.state, j.attempts) for j in jobs(engine)] == [(JobState.DONE, 2)]


def test_slow_worker_cannot_write_after_losing_its_job(engine: Engine, claim: Claim) -> None:
    add(engine, claim)

    def slow(_job: LeasedJob) -> Done:
        expire_leases(engine)
        assert Runner(engine, {"s": Step(succeed)}).run_one()  # another worker does it meanwhile

        def save(session: Session) -> None:
            session.execute(update(Claim).values(status=ClaimStatus.FAILED))

        return Done(save)

    assert Runner(engine, {"s": Step(slow)}).run_one()
    assert [(j.state, j.attempts) for j in jobs(engine)] == [(JobState.DONE, 2)]
    with Session(engine) as session:
        assert session.scalars(select(Claim.status)).one() is ClaimStatus.QUEUED
        assert len(session.scalars(select(AuditEvent)).all()) == 1


def test_slow_worker_that_fails_cannot_requeue_a_finished_job(engine: Engine) -> None:
    add(engine)

    def slow(_job: LeasedJob) -> Done:
        expire_leases(engine)
        assert Runner(engine, {"s": Step(succeed)}).run_one()
        raise ValueError

    assert Runner(engine, {"s": Step(slow)}).run_one()
    assert [j.state for j in jobs(engine)] == [JobState.DONE]


def test_old_lease_is_refused_everywhere(engine: Engine) -> None:
    add(engine)
    old = lease(engine)
    expire_leases(engine)
    assert old and lease(engine)
    with Session(engine) as session:
        with pytest.raises(LeaseLost):
            queue.finish(session, old, duration_ms=1, cost_inr=Decimal(0))
        with pytest.raises(LeaseLost):
            queue.retry(session, old, "x", delay_seconds=0)
        with pytest.raises(LeaseLost):
            queue.fail(session, old, "x")
        with pytest.raises(LeaseLost):
            queue.renew(session, old, 30)


def test_a_job_that_keeps_killing_workers_is_given_up(engine: Engine, claim: Claim) -> None:
    errors: list[str] = []
    step = Step(succeed, lambda _s, _j, error: errors.append(error))
    add(engine, claim, max_attempts=2)
    for _ in range(2):
        assert lease(engine)
        expire_leases(engine)
    assert lease(engine) is None
    assert Runner(engine, {"s": step}).run_one()
    assert [(j.state, j.attempts) for j in jobs(engine)] == [(JobState.FAILED, 2)]
    assert len(errors) == 1


def test_stuck_step_loses_its_lease_after_the_timeout(engine: Engine) -> None:
    add(engine)
    release = threading.Event()

    def stuck(_job: LeasedJob) -> Done:
        release.wait(20)
        return Done(nothing)

    runner = Runner(engine, {"s": Step(stuck, timeout_seconds=0)}, lease_seconds=0.6)
    thread = threading.Thread(target=runner.run_one)
    thread.start()
    other, deadline = Runner(engine, {"s": Step(succeed)}), time.monotonic() + 10
    while [j.state for j in jobs(engine)] != [JobState.DONE]:
        assert time.monotonic() < deadline
        other.run_one()
        time.sleep(0.05)
    release.set()
    thread.join()
    assert jobs(engine)[0].attempts == 2


def test_many_workers_never_run_the_same_job(engine: Engine) -> None:
    for _ in range(60):
        add(engine)
    seen: Counter[int] = Counter()
    lock = threading.Lock()

    def count(job: LeasedJob) -> Done:
        with lock:
            seen[job.id] += 1
        time.sleep(0.002)
        return Done(nothing)

    runner = Runner(engine, {"s": Step(count)})

    def loop() -> None:
        while runner.run_one():
            pass

    threads = [threading.Thread(target=loop) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # A worker may stop early if it only saw rows locked by others, so finish what is left.
    loop()
    assert len(seen) == 60
    assert set(seen.values()) == {1}
