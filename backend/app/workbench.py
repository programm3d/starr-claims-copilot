"""What the officer's screens show, read from the database. Amounts go out as text, never float."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, select, true
from sqlalchemy.orm import Session, aliased

from app.db.models import (
    AdjudicationRow,
    BillLine,
    Claim,
    ClaimSource,
    ClaimStatus,
    CoreSubmission,
    Document,
    ExplanationRow,
    ExtractedField,
    FindingRow,
    NetworkSource,
    OfficerDecision,
    Page,
    Role,
    Run,
    SubmissionState,
    User,
)
from app.domain.models import ClaimType, Decision, FraudFlag, TraceRow
from app.jobs.decision import rules_for
from app.rules.clauses import clause
from app.rules.ruleset import latest_ruleset
from app.settings import Settings

PAGE_SIZE = 50
FRAUD_CLAUSES = ("7.4",)
"""Cited by the text of every fraud finding."""


# The queue


def _latest[T](entity: type[T], *where: ColumnElement[bool], newest: ColumnElement[Any]) -> Any:
    """The newest matching row of a claim or a run, to join with."""
    return aliased(entity, select(entity).where(*where).order_by(newest).limit(1).lateral())


def queue(
    session: Session,
    *,
    status: ClaimStatus | None,
    include_decided: bool,
    decision: Decision | None,
    flagged: bool | None,
    source: ClaimSource | None,
    assigned_to: UUID | None,
    q: str,
    page: int,
) -> dict[str, Any]:
    """Oldest first, because the oldest claim has waited longest."""
    run = _latest(Run, Run.claim_id == Claim.id, newest=Run.number.desc())
    made = _latest(
        AdjudicationRow, AdjudicationRow.run_id == run.id, newest=AdjudicationRow.id.desc()
    )
    core = aliased(
        CoreSubmission,
        select(CoreSubmission)
        .join(OfficerDecision, CoreSubmission.decision_id == OfficerDecision.id)
        .where(OfficerDecision.claim_id == Claim.id)
        .order_by(OfficerDecision.version.desc())
        .limit(1)
        .lateral(),
    )
    final = _latest(
        OfficerDecision,
        OfficerDecision.claim_id == Claim.id,
        newest=OfficerDecision.version.desc(),
    )
    patient = (
        select(ExtractedField.value)
        .where(
            ExtractedField.run_id == run.id,
            ExtractedField.name == "patient_name",
            ExtractedField.chosen,
        )
        .scalar_subquery()
    )
    flags = made.trace["fraud_flags"]
    query = (
        select(Claim, run, made, core, final, patient, User.display_name)
        .select_from(Claim)
        .join(run, true())
        .outerjoin(made, true())
        .outerjoin(core, true())
        .outerjoin(final, true())
        .outerjoin(User, Claim.assigned_to == User.id)
    )
    if status:
        query = query.where(Claim.status == status)
    elif not include_decided:
        query = query.where(Claim.status != ClaimStatus.DECIDED)
    if decision:
        query = query.where(made.decision == decision)
    if flagged is not None:
        count = func.coalesce(func.jsonb_array_length(flags), 0)
        query = query.where(count > 0 if flagged else count == 0)
    if source:
        query = query.where(Claim.source == source)
    if assigned_to:
        query = query.where(Claim.assigned_to == assigned_to)
    if q:
        query = query.where(
            Claim.external_id.icontains(q, autoescape=True)
            | Claim.policy_number.icontains(q, autoescape=True)
            | patient.icontains(q, autoescape=True)
        )
    rows = session.execute(
        query.order_by(Claim.received_at, Claim.id).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)
    )
    return {
        "total": _count(session, query),
        "page": page,
        "page_size": PAGE_SIZE,
        "claims": [
            _summary(claim, holder)
            | {
                "patient": name,
                "plan": (run.policy or {}).get("plan"),
                "step": run.step,
                "recommendation": _totals(made) if made and _shows(run) else None,
                "core": core.state.value if core else None,
                "final": _final(decided)
                if decided and claim.status is ClaimStatus.DECIDED
                else None,
            }
            for claim, run, made, core, decided, name, holder in rows
        ],
    }


def _count(session: Session, query: Select[*tuple[Any, ...]]) -> int:
    rows = query.with_only_columns(Claim.id).order_by(None).subquery()
    return session.scalar(select(func.count()).select_from(rows)) or 0


def _shows(run: Run) -> bool:
    return run.ready_at is not None


def _summary(claim: Claim, holder: str | None) -> dict[str, Any]:
    return {
        "id": str(claim.id),
        "claim_id": claim.external_id,
        "policy_number": claim.policy_number,
        "source": claim.source.value,
        "status": claim.status.value,
        "received_at": claim.received_at.isoformat(),
        "assigned_to": holder,
    }


def claim_type(made: AdjudicationRow) -> str:
    """Recommendations from before there were other types do not name one."""
    return str(made.trace.get("claim_type", ClaimType.INPATIENT.value))


def _totals(made: AdjudicationRow) -> dict[str, Any]:
    return {
        "claim_type": claim_type(made),
        "decision": made.decision.value,
        "billed": str(made.billed),
        "payable": str(made.payable),
        "flags": made.trace["fraud_flags"],
    }


def _final(made: OfficerDecision) -> dict[str, Any]:
    return {
        "action": made.action.value,
        "decision": made.decision.value,
        "payable": str(made.payable),
    }


# One claim


def latest_run(session: Session, claim: Claim) -> Run:
    return session.scalars(
        select(Run).where(Run.claim_id == claim.id).order_by(Run.number.desc()).limit(1)
    ).one()


def latest_adjudication(session: Session, run: Run) -> AdjudicationRow | None:
    return session.scalars(
        select(AdjudicationRow)
        .where(AdjudicationRow.run_id == run.id)
        .order_by(AdjudicationRow.id.desc())
        .limit(1)
    ).first()


def latest_decision(session: Session, claim: Claim) -> OfficerDecision | None:
    return session.scalars(
        select(OfficerDecision)
        .where(OfficerDecision.claim_id == claim.id)
        .order_by(OfficerDecision.version.desc())
        .limit(1)
    ).first()


def latest_submission(session: Session, claim: Claim) -> CoreSubmission | None:
    return session.scalars(
        select(CoreSubmission)
        .join(OfficerDecision, CoreSubmission.decision_id == OfficerDecision.id)
        .where(OfficerDecision.claim_id == claim.id)
        .order_by(OfficerDecision.version.desc())
        .limit(1)
    ).first()


def rules_changed(session: Session, claim: Claim, run: Run, made: AdjudicationRow) -> bool:
    """The recommendation is older than the rules for its admission date."""
    admitted = session.scalar(
        select(ExtractedField.value).where(
            ExtractedField.run_id == run.id,
            ExtractedField.name == "admission_date",
            ExtractedField.chosen,
        )
    )
    now = rules_for(date.fromisoformat(admitted) if admitted else None, claim.received_at)
    return made.ruleset_version != now.ruleset_version


def goes_to_core(claim: Claim, settings: Settings) -> bool:
    """No decision leaves when sending is off. Otherwise test claims stay here unless asked."""
    return settings.core_submit_enabled and (
        claim.source is not ClaimSource.EVAL or settings.eval_auto_submit_to_core
    )


def may_change(decision: OfficerDecision, officer: User) -> bool:
    return decision.officer_id == officer.id or officer.role is Role.ADMIN


def case(session: Session, claim: Claim, viewer: User, settings: Settings) -> dict[str, Any]:
    run = latest_run(session, claim)
    made = latest_adjudication(session, run)
    holder = session.get(User, claim.assigned_to) if claim.assigned_to else None
    core, decision = latest_submission(session, claim), latest_decision(session, claim)
    return _summary(claim, holder.display_name if holder else None) | {
        "mine": claim.assigned_to == viewer.id,
        "version": claim.version,
        "network": claim.network,
        "network_source": claim.network_source.value if claim.network_source else None,
        "can_set_network": claim.status is ClaimStatus.READY
        and claim.network_source is not NetworkSource.REQUEST
        and claim.assigned_to in (None, viewer.id),
        "run": {
            "number": run.number,
            "status": run.status.value,
            "step": run.step,
            "error": run.error,
        },
        "policy": run.policy,
        "pages": _pages(session, run),
        "fields": _fields(session, run),
        "findings": _findings(session, run, made),
        "recommendation": _recommendation(session, run, made) if made else None,
        "decision": _decision(session, claim, decision, viewer) if decision else None,
        "core": {
            "state": core.state.value,
            "error": core.last_error,
            "reference_number": core.reference_number,
            "can_retry": settings.core_submit_enabled
            and core.state is SubmissionState.FAILED
            and decision is not None
            and core.decision_id == decision.id,
        }
        if core
        else None,
    }


def _decision(
    session: Session, claim: Claim, made: OfficerDecision, viewer: User
) -> dict[str, Any]:
    """The newest one. It may be older than the current run, if the claim was sent again."""
    run = session.scalars(
        select(Run)
        .join(AdjudicationRow, AdjudicationRow.run_id == Run.id)
        .where(AdjudicationRow.id == made.adjudication_id)
    ).one()
    return _final(made) | {
        "reason": made.reason,
        "line_changes": made.line_changes,
        "officer": session.get_one(User, made.officer_id).display_name,
        "at": made.created_at.isoformat(),
        "run": run.number,
        "can_change": claim.status is ClaimStatus.DECIDED and may_change(made, viewer),
    }


def _pages(session: Session, run: Run) -> list[dict[str, Any]]:
    rows = session.execute(
        select(Page, Document)
        .join(Document, Page.document_id == Document.id)
        .where(Document.run_id == run.id)
        .order_by(Document.position, Page.page_no)
    )
    return [
        {
            "id": str(page.id),
            "file": document.original_name,
            "page_no": page.page_no,
            "type": page.doc_type.value if page.doc_type else None,
            "width": page.width,
            "height": page.height,
            "quarter_turns": page.quarter_turns,
        }
        for page, document in rows
    ]


def _place(page_id: UUID | None, box: list[Any] | None) -> dict[str, Any]:
    return {"page_id": str(page_id) if page_id else None, "box": box}


def _fields(session: Session, run: Run) -> list[dict[str, Any]]:
    """Every reading of every field, the chosen one first."""
    rows = session.scalars(
        select(ExtractedField)
        .outerjoin(Page, ExtractedField.page_id == Page.id)
        .outerjoin(Document, Page.document_id == Document.id)
        .where(ExtractedField.run_id == run.id)
        .order_by(
            ExtractedField.name, ExtractedField.chosen.desc(), Document.position, Page.page_no
        )
    )
    return [
        {
            "name": row.name,
            "value": row.value,
            "text": row.raw_text,
            "confidence": row.confidence.value,
            "method": row.method,
            "chosen": row.chosen,
            **_place(row.page_id, row.bbox),
        }
        for row in rows
    ]


def _findings(session: Session, run: Run, made: AdjudicationRow | None) -> list[dict[str, Any]]:
    """Flags first, then what an officer must settle, then what is only good to know."""
    rows = session.scalars(
        select(FindingRow).where(FindingRow.run_id == run.id).order_by(FindingRow.id)
    ).all()
    named = {str(row.evidence["claim_id"]) for row in rows if "claim_id" in row.evidence}
    # A seeded claim has no documents, so there is nothing to open.
    others = {
        name: str(claim_id)
        for name, claim_id in session.execute(
            select(Claim.external_id, Claim.id).where(
                Claim.external_id.in_(named),
                select(Run.id).where(Run.claim_id == Claim.id).exists(),
            )
        )
    }
    issues = made.trace["issues"] if made else []
    # A problem with a file is kept as a finding and as an issue. Once is enough.
    repeated = {(issue["code"], issue["message"]) for issue in issues}
    found = [
        {
            "code": row.code,
            "severity": row.severity.value,
            "message": row.message,
            "other_claim": {"claim_id": name, "id": others[name]}
            if (name := str(row.evidence.get("claim_id"))) in others
            else None,
        }
        for row in rows
        if (row.code, row.message) not in repeated
    ]
    found += [
        {
            "code": issue["code"],
            "severity": "issue",
            "message": issue["message"],
            "other_claim": None,
        }
        for issue in issues
    ]
    return sorted(found, key=lambda f: ("flag", "issue", "info").index(str(f["severity"])))


def _recommendation(session: Session, run: Run, made: AdjudicationRow) -> dict[str, Any]:
    lines = [TraceRow.model_validate(row) for row in made.trace["lines"]]
    adjustments = [TraceRow.model_validate(row) for row in made.trace["adjustments"]]
    on_bill = session.scalars(
        select(BillLine).where(BillLine.run_id == run.id).order_by(BillLine.position)
    ).all()
    same = [(row.description, row.amount) for row in on_bill] == [
        (row.label, row.billed) for row in lines
    ]
    shown = []
    for index, row in enumerate(lines):
        source = on_bill[index] if same else None
        shown.append(
            {
                "label": row.label,
                "billed": str(row.billed),
                "payable": str(row.payable),
                "clauses": row.clauses,
                "reason": row.reason,
                "category": source.category.value if source else None,
                "confidence": source.confidence.value if source else None,
                **_place(source.page_id if source else None, source.bbox if source else None),
            }
        )
    return _totals(made) | {
        "ruleset_version": made.ruleset_version,
        "reason": made.trace.get("reason"),
        "clauses": cited_clauses(run, made),
        "explanation": _explanation(session, made),
        "lines": shown,
        "steps": running_total(made.billed, made.payable, lines, adjustments),
    }


def cited_clauses(run: Run, made: AdjudicationRow) -> dict[str, str]:
    """As worded in this member's own policy."""
    plan = (run.policy or {}).get("plan")
    if plan not in latest_ruleset().plans:
        return {}
    cited = {
        n for row in [*made.trace["lines"], *made.trace["adjustments"]] for n in row["clauses"]
    }
    cited |= set(made.clauses)
    if any(flag in made.trace["fraud_flags"] for flag in FraudFlag):
        cited |= set(FRAUD_CLAUSES)
    return {number: clause(plan, number).text for number in sorted(cited)}


def _explanation(session: Session, made: AdjudicationRow) -> dict[str, Any] | None:
    """None until it is written, without an LLM, and when nothing passed the checks."""
    row = session.scalars(
        select(ExplanationRow).where(ExplanationRow.adjudication_id == made.id)
    ).first()
    if row is None or not (row.summary or row.clauses):
        return None
    return {"summary": row.summary, "clauses": row.clauses}


def running_total(
    billed: Decimal, payable: int, lines: Iterable[TraceRow], adjustments: Iterable[TraceRow]
) -> list[dict[str, Any]]:
    """From billed to payable. Lines that lose money for the same reason make one step."""
    lost: dict[tuple[str, tuple[str, ...]], tuple[Decimal, int]] = {}
    for row in lines:
        if row.payable != row.billed:
            key = (row.reason, row.clauses)
            amount, count = lost.get(key, (Decimal(0), 0))
            lost[key] = amount + row.payable - row.billed, count + 1
    changes = [
        (f"{count} bill line{'s' if count > 1 else ''}", amount, clauses, reason)
        for (reason, clauses), (amount, count) in lost.items()
    ]
    changes += [(row.label, row.payable, row.clauses, row.reason) for row in adjustments]
    left = payable - billed - sum((change for _, change, _, _ in changes), Decimal(0))
    if left:
        changes.append(("Not worked out", left, (), "The bill lines are not known yet."))
    steps, total = [], billed
    for label, change, clauses, reason in changes:
        total += change
        steps.append(
            {
                "label": label,
                "change": str(change),
                "total": str(total),
                "clauses": clauses,
                "reason": reason,
            }
        )
    return steps
