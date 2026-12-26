"""Explanations are written after a claim is ready, checked, and shown to the officer."""

import json
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AuditEvent, ExplanationRow, Job, JobState, Run
from app.jobs import decision
from app.jobs.runner import Runner
from app.llm.base import LlmError, Reply
from app.rules.clauses import clause
from tests.integration.test_pipeline import Stack, stack
from tests.integration.test_workbench import case, officer

__all__ = ["officer", "stack"]  # the fixtures


class Explainer:
    """Reads no pages. Explains each clause with its own first words."""

    def __init__(self, change: Any = lambda answer: answer) -> None:
        self.change = change
        self.asked: list[dict[str, Any]] = []

    def ask(self, *, prompt: str, images: tuple[Any, ...] = (), **_: Any) -> Reply:
        if images:
            raise LlmError("busy")
        given = json.loads(prompt)
        self.asked.append(given)
        entries = [
            {"clause": n, "quote": " ".join(text.split()[:6]), "meaning": "A rule of the policy."}
            for n, text in given["clauses"].items()
        ]
        answer = {"summary": f"{given['payable']} is payable.", "clauses": entries}
        return Reply(self.change(answer), "in.model", 10, 5, 100, None)


def use(stack: Stack, llm: Any) -> None:
    stack.pipeline = replace(stack.pipeline, llm=llm)


def explained(stack: Stack) -> int:
    with Session(stack.engine) as session:
        return session.scalar(select(func.count()).select_from(ExplanationRow)) or 0


def test_the_officer_sees_it(stack: Stack, officer: TestClient) -> None:
    llm = Explainer()
    use(stack, llm)
    assert stack.result("CLM010")["payable_amount"] == 44145
    made = case(officer, "CLM010")["recommendation"]
    told = made["explanation"]
    assert told["summary"] == "₹44,145 is payable."
    assert set(told["clauses"]) == set(made["clauses"])
    assert len(told["clauses"]) > 1
    for number, note in told["clauses"].items():
        assert note["quote"] in made["clauses"][number]
    with Session(stack.engine) as session:
        event = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "claim.explained")
        ).one()
    assert event.after
    assert (event.model_id, event.prompt_version) == ("in.model", "explain_v1")
    assert (event.after["dropped"], event.after["summary"]) == ([], True)
    # Nothing that says whose claim it is leaves for this.
    (given,) = llm.asked
    assert set(given) == {
        "plan", "claim_type", "decision", "billed", "payable", "steps", "items",
        "suspected_fraud", "clauses",
    }  # fmt: skip


def test_what_is_made_up_is_not_shown(stack: Stack, officer: TestClient) -> None:
    def lie(answer: dict[str, Any]) -> dict[str, Any]:
        entries = [
            entry | {"quote": "Everything is always paid in full."} for entry in answer["clauses"]
        ]
        return {"summary": "₹99,999 is payable.", "clauses": entries}

    use(stack, Explainer(lie))
    assert stack.result("CLM010")["payable_amount"] == 44145
    assert case(officer, "CLM010")["recommendation"]["explanation"] is None
    with Session(stack.engine) as session:
        event = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "claim.explained")
        ).one()
    assert event.after
    assert len(event.after["dropped"]) > 1


def test_a_claim_is_ready_before_and_without_an_explanation(stack: Stack) -> None:
    class Broken:
        def ask(self, **_: Any) -> Reply:
            raise LlmError("busy")

    use(stack, Broken())
    urls = [stack.send("CLM010"), stack.send("CLM001")]
    runner = Runner(stack.engine, stack.pipeline.steps())
    for _ in range(100):
        with Session(stack.engine) as session:
            waiting = set(session.scalars(select(Job.step).where(Job.state == JobState.QUEUED)))
        if waiting <= {"explain"}:
            break
        runner.run_one()
    assert waiting == {"explain"}, "it comes after all other work"
    assert {stack.status(url)["status"] for url in urls} == {"ready"}
    before = [stack.status(url) for url in urls]
    stack.work()
    assert [stack.status(url) for url in urls] == before
    assert explained(stack) == 0
    with Session(stack.engine) as session:
        failed = session.scalars(select(Job).where(Job.step == "explain")).all()
        assert {(job.state, job.attempts) for job in failed} == {(JobState.FAILED, 2)}


def test_no_call_without_an_llm(stack: Stack) -> None:
    stack.result("CLM010")
    with Session(stack.engine) as session:
        assert session.scalar(select(func.count()).where(Job.step == "explain")) == 0


def test_a_claim_worked_out_again_is_explained_again(stack: Stack) -> None:
    llm = Explainer()
    use(stack, llm)
    stack.result("CLM010")
    with Session(stack.engine) as session, session.begin():
        run_id = session.scalars(select(Run.id)).one()
        for _ in range(2):
            decision.decide(session, run_id=run_id, explain=True)
    stack.work()
    assert explained(stack) == 2, "the first and the newest recommendation"
    assert len(llm.asked) == 2, "never twice for the same one"


def test_a_flagged_claim_explains_the_fraud_clause(stack: Stack, officer: TestClient) -> None:
    llm = Explainer()
    use(stack, llm)
    stack.result("CLM008")
    assert "7.4" in case(officer, "CLM008")["recommendation"]["explanation"]["clauses"]
    assert llm.asked[0]["suspected_fraud"] == ["total_mismatch"]


@pytest.mark.parametrize("number", ["4.1", "4.3"])
def test_each_plan_gets_its_own_wording(number: str) -> None:
    texts = {
        clause(plan, number).text
        for plan in ("Starr Smart Health", "Starr Family Floater", "Starr Senior Care")
    }
    assert len(texts) == 3
