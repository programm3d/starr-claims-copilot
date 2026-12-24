import json
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core_adapter import outbox, policies
from app.core_adapter.client import CoreClient, CorePolicy
from app.core_adapter.faults import CoreRefused
from app.core_adapter.reconcile import core_steps
from app.db.models import (
    AdjudicationRow,
    AuditEvent,
    Claim,
    CoreSubmission,
    Job,
    JobState,
    OfficerAction,
    OfficerDecision,
    PolicyRecord,
    Role,
    Run,
    SubmissionState,
    User,
)
from app.domain.models import Decision
from app.jobs.runner import Runner
from tests.fake_core import PASSWORD, USERNAME, FakeCore


@pytest.fixture
def core() -> Iterator[FakeCore]:
    with FakeCore() as fake:
        yield fake


def runner(engine: Engine, core: FakeCore) -> Runner:
    client = CoreClient(core.url, USERNAME, PASSWORD, sleep=lambda _: None)
    return Runner(engine, core_steps(engine, client))


def decide(engine: Engine, claim: Claim, payable: int, decision: str = "partial") -> UUID:
    """An officer's decision, saved the way the workbench will save it."""
    with Session(engine) as session, session.begin():
        officer = session.scalar(select(User)) or User(
            username="o", display_name="O", role=Role.OFFICER, password_hash="x"
        )
        version = session.query(OfficerDecision).count() + 1
        run = Run(claim_id=claim.id, number=version, request_hash="h")
        session.add_all([officer, run])
        session.flush()
        row = AdjudicationRow(
            run_id=run.id, ruleset_version="t", decision=Decision(decision),
            billed=Decimal(9000), payable=payable, clauses=["2.1", "4.2"], trace={},
        )  # fmt: skip
        session.add(row)
        session.flush()
        made = OfficerDecision(
            claim_id=claim.id, version=version, adjudication_id=row.id, officer_id=officer.id,
            action=OfficerAction.APPROVE, decision=Decision(decision), payable=payable,
        )  # fmt: skip
        session.add(made)
        return outbox.queue_decision(session, made).id


def work(run: Runner, engine: Engine, times: int = 30) -> None:
    """Run jobs until none is left, without waiting for backoff. Confirm loops end by `times`."""
    for _ in range(times):
        make_due(engine)
        if not run.run_one():
            return


def make_due(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Job).where(Job.state == JobState.QUEUED).values(run_after=func.now())
        )


def rows(engine: Engine) -> list[CoreSubmission]:
    query = select(CoreSubmission).join(OfficerDecision).order_by(OfficerDecision.version)
    with Session(engine) as session:
        return list(session.scalars(query))


def states(engine: Engine) -> list[SubmissionState]:
    return [row.state for row in rows(engine)]


def actions(engine: Engine) -> list[str]:
    with Session(engine) as session:
        found = session.scalars(select(AuditEvent.action).order_by(AuditEvent.id))
        return [a for a in found if a != "step.completed"]


def test_sent_then_confirmed(engine: Engine, claim: Claim, core: FakeCore) -> None:
    decide(engine, claim, 4500)
    assert states(engine) == [SubmissionState.PENDING]
    run = runner(engine, core)
    assert run.run_one()
    assert states(engine) == [SubmissionState.SUBMITTED]
    work(run, engine)
    (row,), (sent,) = rows(engine), core.submissions
    assert (row.state, row.reference_number, row.attempts) == ("confirmed", "REF0001", 1)
    assert (sent.claim_id, sent.decision, sent.amount) == ("C1", "PARTIAL", "4500")
    assert (sent.remarks, sent.request_id) == ("Policy clauses: 2.1, 4.2.", str(row.request_id))
    assert row.request_id == outbox.request_id(claim.id, 1)
    assert actions(engine) == ["core.submitted", "core.confirmed"]


def test_query_amount_is_marked_provisional(engine: Engine, claim: Claim, core: FakeCore) -> None:
    decide(engine, claim, 4500, "query")
    runner(engine, core).run_one()
    assert core.submissions[0].remarks.startswith("Provisional")
    assert outbox.remarks(Decision.APPROVE, []) == "Officer decision."


def test_nothing_is_queued_if_the_decision_is_not_saved(engine: Engine, claim: Claim) -> None:
    decide(engine, claim, 1)
    with pytest.raises(RuntimeError), Session(engine) as session, session.begin():
        first = session.scalars(select(OfficerDecision)).one()
        second = OfficerDecision(
            claim_id=claim.id, version=2, adjudication_id=first.adjudication_id,
            officer_id=first.officer_id, action=first.action, decision=first.decision, payable=2,
        )  # fmt: skip
        session.add(second)
        outbox.queue_decision(session, second)
        raise RuntimeError
    with Session(engine) as session:
        assert session.query(Job).count() == session.query(CoreSubmission).count() == 1


@pytest.mark.parametrize("when", ["before the core gets it", "after the core has it"])
def test_worker_killed_while_sending(
    engine: Engine, claim: Claim, core: FakeCore, when: str
) -> None:
    decide(engine, claim, 4500)
    if when.startswith("before"):
        core.latency = 30
    else:
        core.script_for, core.script = "SubmitClaimDecision", ["lost"] * 8
    url = engine.url.render_as_string(hide_password=False)
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "tests.integration.core_worker", url, core.url],
        cwd=Path(__file__).parents[2],
    )
    deadline = time.monotonic() + 30
    while states(engine) != [SubmissionState.SENDING] or (
        when.startswith("after") and not core.submissions
    ):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    process.kill()
    process.wait()
    core.latency, core.script = 0, []
    run = runner(engine, core)
    while states(engine) != [SubmissionState.CONFIRMED]:
        assert time.monotonic() < deadline
        make_due(engine)
        run.run_one()
        time.sleep(0.05)
    assert len(core.submissions) == 1
    assert set(core.request_ids) == {str(outbox.request_id(claim.id, 1))}


def test_two_workers_send_once(engine: Engine, claim: Claim, core: FakeCore) -> None:
    decide(engine, claim, 4500)
    core.latency = 0.05
    threads = [threading.Thread(target=runner(engine, core).run_one) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(core.request_ids) == len(core.submissions) == 1


# Failure and the Retry button


def test_outage_then_retry_button(engine: Engine, claim: Claim, core: FakeCore) -> None:
    submission = decide(engine, claim, 4500)
    core.busy_rate = 1.0
    run = runner(engine, core)
    work(run, engine)
    (row,) = rows(engine)
    assert (row.state, row.attempts) == ("failed", outbox.SUBMIT_ATTEMPTS)
    assert row.last_error == "CoreUnavailable: SYSTEM_BUSY"
    core.busy_rate = 0
    with Session(engine) as session, session.begin():
        outbox.retry_failed(session, submission, actor="user:1")
    with pytest.raises(outbox.CannotRetry), Session(engine) as session, session.begin():
        outbox.retry_failed(session, submission, actor="user:1")  # a second click
    work(run, engine)
    assert states(engine) == [SubmissionState.CONFIRMED]
    assert len(core.submissions) == 1
    expected = ["step.failed", "core.retry_requested", "core.submitted", "core.confirmed"]
    assert actions(engine) == expected


def test_refusal_is_not_repeated(engine: Engine, claim: Claim, core: FakeCore) -> None:
    decide(engine, claim, 4500)
    core.script_for, core.script = "SubmitClaimDecision", ["400|x"]
    work(runner(engine, core), engine)
    (row,) = rows(engine)
    assert (row.state, row.attempts) == ("failed", 1)
    assert core.calls["SubmitClaimDecision"] == 1


# A changed decision


def test_changed_decision_is_a_new_submission(engine: Engine, claim: Claim, core: FakeCore) -> None:
    run = runner(engine, core)
    decide(engine, claim, 4500)
    run.run_one()
    decide(engine, claim, 5000)
    work(run, engine)
    # The first is not compared: the core now reports the second.
    assert states(engine) == [SubmissionState.SUBMITTED, SubmissionState.CONFIRMED]
    assert [s.amount for s in core.submissions] == ["4500", "5000"]
    assert len(set(core.request_ids)) == 2


def test_an_unsent_older_decision_is_dropped(engine: Engine, claim: Claim, core: FakeCore) -> None:
    old = decide(engine, claim, 4500)
    decide(engine, claim, 5000)
    work(runner(engine, core), engine)
    assert states(engine) == [SubmissionState.FAILED, SubmissionState.CONFIRMED]
    assert [s.amount for s in core.submissions] == ["5000"]
    assert "core.replaced" in actions(engine)
    with pytest.raises(outbox.CannotRetry), Session(engine) as session, session.begin():
        outbox.retry_failed(session, old, actor="user:1")


def test_newer_decision_waits_while_the_older_is_being_sent(
    engine: Engine, claim: Claim, core: FakeCore
) -> None:
    decide(engine, claim, 4500)
    core.latency = 0.4
    sending = threading.Thread(target=runner(engine, core).run_one)
    sending.start()
    while states(engine) != [SubmissionState.SENDING]:
        time.sleep(0.01)
    decide(engine, claim, 5000)
    run = runner(engine, core)
    assert run.run_one()
    assert core.submissions == []  # it did not overtake
    assert states(engine) == [SubmissionState.SENDING, SubmissionState.PENDING]
    sending.join()
    core.latency = 0
    work(run, engine)
    assert [s.amount for s in core.submissions] == ["4500", "5000"]


def test_decisions_on_a_claim_take_turns(engine: Engine, claim: Claim) -> None:
    first, second = decide(engine, claim, 4500), decide(engine, claim, 5000)
    with Session(engine) as one, one.begin():
        outbox.locked(one, first)
        with pytest.raises(OperationalError, match="lock timeout"), Session(engine) as two:
            two.execute(text("SET lock_timeout = '100ms'"))
            outbox.locked(two, second)


# Reconciling


@pytest.mark.parametrize("change", [{"PayableAmount": "4501"}, {"ReferenceNumber": "OTHER"}])
def test_difference_is_reported_and_left_alone(
    engine: Engine, claim: Claim, core: FakeCore, change: dict[str, str]
) -> None:
    decide(engine, claim, 4500)
    core.override = change
    run = runner(engine, core)
    work(run, engine)
    (row,) = rows(engine)
    assert (row.state, row.reference_number) == ("mismatch", "REF0001")
    assert actions(engine)[-1] == "core.mismatch"
    make_due(engine)
    assert not run.run_one()
    assert len(core.request_ids) == 1


def test_same_amount_written_differently(engine: Engine, claim: Claim, core: FakeCore) -> None:
    decide(engine, claim, 4500)
    core.override = {"PayableAmount": "4500.00"}
    work(runner(engine, core), engine)
    assert states(engine) == [SubmissionState.CONFIRMED]


@pytest.mark.parametrize("problem", ["busy", "unknown claim", "no amount"])
def test_unconfirmed_is_checked_again_in_ten_minutes(
    engine: Engine, claim: Claim, core: FakeCore, problem: str
) -> None:
    decide(engine, claim, 4500)
    run = runner(engine, core)
    run.run_one()
    kept = list(core.submissions)
    if problem == "busy":
        core.busy_rate = 1.0
    elif problem == "unknown claim":
        core.submissions.clear()
    else:
        core.override = {"PayableAmount": ""}
    make_due(engine)
    assert run.run_one()
    (row,) = rows(engine)
    assert row.state is SubmissionState.SUBMITTED
    assert row.last_error and row.last_error.startswith("Not confirmed yet")
    with Session(engine) as session:
        waits = select(func.extract("epoch", Job.run_after - func.now())).where(
            Job.state == JobState.QUEUED
        )
        (wait,) = session.scalars(waits).all()
        assert 590 < wait <= 600
    core.busy_rate, core.override, core.submissions = 0, {}, kept
    work(run, engine)
    assert states(engine) == [SubmissionState.CONFIRMED]
    assert rows(engine)[0].last_error is None


# Member records


def test_policy_copy_lasts_a_day_and_can_be_refreshed(engine: Engine) -> None:
    policy = CorePolicy(
        "STH1", "SMART", "Rao & Co", 52, date(1974, 3, 9), Decimal(5), date(2024, 1, 2)
    )
    with Session(engine) as session, session.begin():
        assert policies.cached(session, "STH1") is None
        policies.save(session, policy)
    with Session(engine) as session, session.begin():
        found = policies.cached(session, "STH1")
        assert found and (found.member_name, found.age) == ("Rao & Co", 52)
        assert found.plan == policies.plan_name(policy) != "SMART"
        old = func.now() - func.make_interval(0, 0, 0, 0, 25)
        session.execute(update(PolicyRecord).values(fetched_at=old))
    with Session(engine) as session, session.begin():
        assert policies.cached(session, "STH1") is None
        policies.save(session, policy)
        assert policies.cached(session, "STH1") is not None


def test_plan_without_rules_is_refused() -> None:
    policy = CorePolicy("S", "GOLD", "A", 1, date(2000, 1, 1), Decimal(5), date(2024, 1, 2))
    with pytest.raises(CoreRefused, match="UNKNOWN_PLAN"):
        policies.plan_name(policy)


def test_audit_holds_what_was_sent(engine: Engine, claim: Claim, core: FakeCore) -> None:
    decide(engine, claim, 4500)
    runner(engine, core).run_one()
    with Session(engine) as session:
        event = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "core.submitted")
        ).one()
        assert event.after == {
            "reference_number": "REF0001", "request_id": core.request_ids[0],
            "decision_version": 1, "decision": "partial", "payable": 4500,
        }  # fmt: skip
        assert "token" not in json.dumps(event.after)
