"""Explains a finished recommendation. The claim is ready before this starts and never waits."""

from decimal import Decimal
from functools import partial

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit.log import record
from app.db.models import AdjudicationRow, ExplanationRow, Run
from app.domain.models import Category, ClaimType, Decision, FraudFlag, TraceRow
from app.explain.explain import PROMPT_VERSION, Explanation, Given, GivenItem, GivenStep, ask
from app.jobs.decision import is_current
from app.jobs.queue import LeasedJob
from app.jobs.runner import Done
from app.llm.base import Llm, Reply
from app.rules.catalog import item_category
from app.workbench import cited_clauses, latest_adjudication, running_total


def explain(engine: Engine, llm: Llm | None, job: LeasedJob) -> Done:
    """An LLM error is raised, so the queue tries once more and the failure is in the audit."""
    with Session(engine) as session:
        run = session.get_one(Run, job.run_id)
        made = latest_adjudication(session, run)
        given = (
            _given(run, made)
            if made and is_current(session, run) and not _explained(session, made)
            else None
        )
    if llm is None or given is None or made is None:
        return Done(lambda _session: None)
    explanation, reply = ask(llm, given)
    save = partial(_save, run=run, made=made, explanation=explanation, reply=reply)
    return Done(save, reply.cost_inr or Decimal(0))


def _explained(session: Session, made: AdjudicationRow) -> bool:
    mine = select(ExplanationRow.id).where(ExplanationRow.adjudication_id == made.id)
    return session.scalar(mine) is not None


def _given(run: Run, made: AdjudicationRow) -> Given | None:
    """None when no clause is cited, or the plan is not known: there is nothing to explain."""
    clauses = cited_clauses(run, made)
    if not clauses:
        return None
    lines = [TraceRow.model_validate(row) for row in made.trace["lines"]]
    adjustments = [TraceRow.model_validate(row) for row in made.trace["adjustments"]]
    return Given(
        plan=(run.policy or {})["plan"],
        claim_type=ClaimType(made.trace.get("claim_type", ClaimType.INPATIENT)),
        decision=Decision(made.decision),
        billed=made.billed,
        payable=made.payable,
        steps=tuple(
            GivenStep.model_validate(step)
            for step in running_total(made.billed, made.payable, lines, adjustments)
        ),
        items=tuple(
            GivenItem(item=row.label, billed=row.billed, payable=row.payable, clauses=row.clauses)
            for row in lines
            # Names made only of words we know. Any other text on a bill could be an instruction.
            if row.clauses and item_category(row.label) is not Category.UNKNOWN
        ),
        clauses=clauses,
        fraud_flags=tuple(FraudFlag(flag) for flag in made.trace["fraud_flags"]),
    )


def _save(
    session: Session, *, run: Run, made: AdjudicationRow, explanation: Explanation, reply: Reply
) -> None:
    kept = explanation.model_dump(mode="json", include={"summary", "clauses"})
    new = session.scalar(
        insert(ExplanationRow)
        .values(adjudication_id=made.id, **kept)
        .on_conflict_do_nothing(index_elements=[ExplanationRow.adjudication_id])
        .returning(ExplanationRow.id)
    )
    if new is None:
        return  # the same recommendation was explained in the meantime
    record(
        session,
        "claim.explained",
        claim_id=run.claim_id,
        after={
            "run": run.number,
            "summary": explanation.summary is not None,
            "clauses": sorted(explanation.clauses),
            "dropped": list(explanation.dropped),
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "llm_ms": reply.latency_ms,
            "cost_inr": str(reply.cost_inr or 0),
        },
        model_id=reply.model_id,
        prompt_version=PROMPT_VERSION,
    )
