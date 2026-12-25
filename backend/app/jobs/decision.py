"""The last step: fraud checks, then the rules, saved with everything that explains them."""

from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from app.audit.log import record
from app.db.models import (
    AdjudicationRow,
    BillIndexRow,
    Claim,
    ClaimStatus,
    Confidence,
    ExtractedField,
    FindingRow,
    Run,
    RunStatus,
)
from app.domain.models import (
    Adjudication,
    ClaimFacts,
    Decision,
    FraudFlag,
    Issue,
    Policy,
    Severity,
    TraceRow,
)
from app.fraud.models import ClaimEvidence, FraudResult, IndexedBill, Reading, Source
from app.fraud.signals import check, normalize_bill_no
from app.jobs.facts import Facts, PolicyUsed, Problem
from app.jobs.queue import LeasedJob, enqueue
from app.rules.engine import adjudicate
from app.rules.ruleset import current_ruleset

DERIVED = "derived"
"""Method of a value that no page shows, such as a sum or a corrected date."""


def is_current(session: Session, run: Run) -> bool:
    newest = session.scalar(select(func.max(Run.number)).where(Run.claim_id == run.claim_id))
    return newest == run.number


def assess(
    evidence: ClaimEvidence,
    facts: Facts,
    used: PolicyUsed,
    problems: tuple[Problem, ...],
    *,
    claim_type: str,
    network: bool | None,
) -> tuple[FraudResult, Adjudication]:
    """No I/O: the same input always gives the same answer."""
    fraud = check(evidence)
    issues = [Issue(code=p.code, message=p.message) for p in problems if p.needs_officer]
    if used.problem:
        issues.append(Issue(code="policy_unverified", message=used.problem))
    issues += [*fraud.issues, *facts.issues]
    ruleset = current_ruleset()
    if used.plan is None or used.sum_insured is None:
        message = "The plan or the sum insured is not known, so nothing was worked out."
        issues.append(Issue(code="plan_unknown", message=message))
        return fraud, _not_worked_out(facts, issues, fraud.flags)
    claim = ClaimFacts(
        lines=facts.lines,
        rooms=facts.rooms,
        admitted=fraud.admitted,
        discharged=fraud.discharged,
        condition=facts.condition,
        claim_type=claim_type,
        network=network,
        eyes=facts.eyes,
    )
    policy = Policy(
        plan=used.plan,
        age=used.age,
        sum_insured=used.sum_insured,
        first_start=used.first_start,
    )
    return fraud, adjudicate(claim, policy, ruleset, fraud_flags=fraud.flags, issues=issues)


def _not_worked_out(
    facts: Facts, issues: list[Issue], flags: tuple[FraudFlag, ...] = ()
) -> Adjudication:
    rows = tuple(
        TraceRow(
            label=line.description,
            billed=line.amount,
            payable=Decimal(0),
            clauses=(),
            reason="Not worked out yet: an officer has to look first.",
        )
        for line in facts.lines
    )
    return Adjudication(
        ruleset_version=current_ruleset().ruleset_version,
        decision=Decision.QUERY,
        billed=facts.total_billed or Decimal(0),
        payable=0,
        clauses=(),
        lines=rows,
        adjustments=(),
        issues=tuple(issues),
        fraud_flags=flags,
    )


def decide(session: Session, *, run_id: UUID) -> None:
    # One at a time, or two claims with the same bill could both look before either is indexed.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext('bill_index'))"))
    run = session.get_one(Run, run_id, with_for_update=True)
    claim = session.get_one(Claim, run.claim_id, with_for_update=True)
    facts = Facts.model_validate(run.facts or {})
    used = PolicyUsed.model_validate(run.policy)
    problems = tuple(Problem.model_validate(p) for p in run.problems)

    readings = list(facts.readings)
    if used.member_name:
        readings.append(
            Reading(
                source=Source.CORE,
                name=used.member_name,
                age=used.age,
                birth_year=used.birth_year,
            )
        )
    evidence = ClaimEvidence(
        claim_id=claim.external_id,
        policy_number=claim.policy_number,
        received_at=claim.received_at,
        readings=tuple(readings),
        bills=facts.bills,
        index=_seen_before(session, claim, facts),
        lab_dates=facts.lab_dates,
    )
    fraud, result = assess(
        evidence, facts, used, problems, claim_type=claim.claim_type, network=claim.network
    )

    session.execute(delete(FindingRow).where(FindingRow.run_id == run.id))
    session.add_all(
        FindingRow(
            run_id=run.id,
            code=finding.code,
            severity=finding.severity,
            message=finding.message,
            evidence=finding.evidence,
        )
        for finding in fraud.findings
    )
    session.add_all(
        FindingRow(run_id=run.id, code=p.code, severity=Severity.INFO, message=p.message)
        for p in problems
    )
    _choose_fields(session, run, facts, fraud)
    if is_current(session, run):
        _index_bills(session, claim, facts, fraud)
        _recheck_later_claims(session, claim, facts)
    _finish(session, run, claim, result)


def recheck(session: Session, *, run_id: UUID) -> None:
    """An earlier claim turned out to have the same bill. Its files took longer than ours."""
    run = session.get_one(Run, run_id)
    claim = session.get_one(Claim, run.claim_id)
    if run.status is not RunStatus.READY or not is_current(session, run):
        return  # `decide` is still to come, or a newer run has taken over
    if claim.status is ClaimStatus.DECIDED:
        message = "After the decision, an earlier claim with the same bill was found."
        session.add(
            FindingRow(
                run_id=run.id,
                code=FraudFlag.DUPLICATE_BILL.value,
                severity=Severity.FLAG,
                message=message,
            )
        )
        record(session, "claim.duplicate_found_late", claim_id=claim.id, after={"run": run.number})
        return
    decide(session, run_id=run_id)


def give_up(session: Session, job: LeasedJob, _error: str) -> None:
    """Even if this step itself breaks, the claim ends with an officer."""
    run = session.get_one(Run, job.run_id, with_for_update=True)
    claim = session.get_one(Claim, run.claim_id, with_for_update=True)
    message = "The claim could not be worked out automatically."
    issue = Issue(code="processing_failed", message=message)
    _finish(session, run, claim, _not_worked_out(Facts(), [issue]))


def _finish(session: Session, run: Run, claim: Claim, result: Adjudication) -> None:
    trace = result.model_dump(
        mode="json", include={"lines", "adjustments", "issues", "fraud_flags"}
    )
    session.add(
        AdjudicationRow(
            run_id=run.id,
            ruleset_version=result.ruleset_version,
            decision=result.decision,
            billed=result.billed,
            payable=result.payable,
            clauses=list(result.clauses),
            trace=trace,
        )
    )
    run.status, run.step = RunStatus.READY, None
    run.ready_at = run.ready_at or func.now()
    if is_current(session, run) and claim.status is not ClaimStatus.DECIDED:
        claim.status, claim.ready_at = ClaimStatus.READY, claim.ready_at or func.now()
        claim.version += 1  # so nobody accepts a recommendation they have not seen
    record(
        session,
        "claim.adjudicated",
        claim_id=claim.id,
        after={
            "run": run.number,
            "decision": result.decision.value,
            "payable": result.payable,
            "fraud_flags": [flag.value for flag in result.fraud_flags],
            "issues": [issue.code for issue in result.issues],
        },
        ruleset_version=result.ruleset_version,
    )


# The bill index


def _numbers(facts: Facts) -> list[str]:
    return [n for n in dict.fromkeys(normalize_bill_no(b.bill_no) for b in facts.bills) if n]


def _seen_before(session: Session, claim: Claim, facts: Facts) -> tuple[IndexedBill, ...]:
    rows = session.execute(
        select(BillIndexRow, Claim.external_id)
        .join(Claim, BillIndexRow.claim_id == Claim.id)
        .where(
            BillIndexRow.claim_id != claim.id,
            or_(
                BillIndexRow.bill_no.in_(_numbers(facts)),
                BillIndexRow.policy_number == claim.policy_number,
            ),
        )
    )
    return tuple(
        IndexedBill(
            claim_id=external_id,
            bill_no=row.bill_no,
            received_at=row.received_at,
            policy_number=row.policy_number,
            admitted=row.admitted,
            discharged=row.discharged,
            line_total=row.line_total,
        )
        for row, external_id in rows
    )


def _index_bills(session: Session, claim: Claim, facts: Facts, fraud: FraudResult) -> None:
    session.execute(delete(BillIndexRow).where(BillIndexRow.claim_id == claim.id))
    totals = {normalize_bill_no(b.bill_no): b.line_total for b in facts.bills}
    session.add_all(
        BillIndexRow(
            bill_no=number,
            claim_id=claim.id,
            policy_number=claim.policy_number,
            admitted=fraud.admitted,
            discharged=fraud.discharged,
            line_total=totals[number],
            received_at=claim.received_at,
        )
        for number in _numbers(facts)
    )


def _recheck_later_claims(session: Session, claim: Claim, facts: Facts) -> None:
    later = session.scalars(
        select(BillIndexRow.claim_id)
        .where(
            BillIndexRow.bill_no.in_(_numbers(facts)),
            BillIndexRow.claim_id != claim.id,
            BillIndexRow.received_at > claim.received_at,
        )
        .distinct()
    )
    for claim_id in later:
        newest = session.scalars(
            select(Run).where(Run.claim_id == claim_id).order_by(Run.number.desc()).limit(1)
        ).first()
        flagged = newest and session.scalar(
            select(FindingRow.id).where(
                FindingRow.run_id == newest.id,
                FindingRow.code == FraudFlag.DUPLICATE_BILL.value,
            )
        )
        if newest and not flagged:
            enqueue(session, "recheck", claim_id=claim_id, run_id=newest.id)


# The values the result shows


def _choose_fields(session: Session, run: Run, facts: Facts, fraud: FraudResult) -> None:
    """Points each result to the page that shows it, or adds a value that no page shows."""
    results: dict[str, str | date | Decimal | None] = {
        "patient_name": fraud.patient_name,
        "admission_date": fraud.admitted,
        "discharge_date": fraud.discharged,
        "diagnosis": facts.diagnosis,
        "total_billed": facts.total_billed,
    }
    mine = ExtractedField.run_id == run.id
    session.execute(
        update(ExtractedField)
        .where(mine, ExtractedField.name.in_(results))
        .values(chosen=False)
        .execution_options(synchronize_session=False)
    )
    session.execute(delete(ExtractedField).where(mine, ExtractedField.method == DERIVED))
    surest = case({c.value: i for i, c in enumerate(Confidence)}, value=ExtractedField.confidence)
    for name, value in results.items():
        if value is None:
            continue
        shown = session.scalar(
            select(ExtractedField.id)
            .where(mine, ExtractedField.name == name, ExtractedField.value == str(value))
            .order_by(surest, ExtractedField.id)
            .limit(1)
        )
        if shown:
            session.execute(
                update(ExtractedField)
                .where(ExtractedField.id == shown)
                .values(chosen=True)
                .execution_options(synchronize_session=False)
            )
        else:
            session.add(
                ExtractedField(
                    run_id=run.id,
                    name=name,
                    value=str(value),
                    confidence=Confidence.MEDIUM,
                    method=DERIVED,
                    chosen=True,
                )
            )
