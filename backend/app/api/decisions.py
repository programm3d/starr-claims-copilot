"""What an officer decides, and what can be looked up about it afterwards."""

from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import reports, workbench
from app.api.claims import Tx, locked_claim
from app.api.sessions import Config, Officer
from app.audit.log import record, user
from app.core_adapter import outbox
from app.db.models import (
    AdjudicationRow,
    Claim,
    ClaimStatus,
    FindingRow,
    OfficerAction,
    OfficerDecision,
    User,
)
from app.domain.models import Decision, Severity, TraceRow

MIN_REASON = 10
PAYS = (Decision.APPROVE, Decision.PARTIAL)

router = APIRouter(prefix="/api")


class LineOverride(BaseModel):
    line: int = Field(ge=0)
    """Its place in the recommendation's lines, from 0."""
    payable: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    action: OfficerAction
    decision: Decision | None = None
    payable_amount: int | None = Field(default=None, ge=0, le=10**10)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None
    line_overrides: list[LineOverride] = Field(default=[], max_length=1000)


@router.post("/claims/{claim_id}/decision", status_code=204)
def decide(claim_id: UUID, body: DecisionIn, session: Tx, officer: Officer, cfg: Config) -> None:
    claim = locked_claim(session, claim_id)
    if claim.version != body.version:
        raise HTTPException(409, "This claim has changed since you opened it. Look at it again.")
    run = workbench.latest_run(session, claim)
    made = workbench.latest_adjudication(session, run)
    earlier = workbench.latest_decision(session, claim)
    _check_may_decide(claim, officer, body, earlier)
    if made is None:
        raise HTTPException(409, "There is no recommendation for this claim yet.")
    if claim.status is ClaimStatus.READY and workbench.rules_changed(session, claim, run, made):
        message = "The rules for this claim have changed since. Use “Process again” first."
        raise HTTPException(409, message)

    decision, payable, changes = made.decision, made.payable, list[dict[str, Any]]()
    if body.action is OfficerAction.OVERRIDE:
        decision, payable, changes = _changed(body, made)
        # Changing a decision is compared with that decision, not with the recommendation.
        now = earlier if claim.status is ClaimStatus.DECIDED and earlier else made
        if (decision, payable) == (now.decision, now.payable) and not changes:
            raise HTTPException(422, "This is the same as what is there now. Change something.")
    elif body.decision or body.payable_amount is not None or body.line_overrides:
        raise HTTPException(422, "Accepting takes the recommendation as it is. Override instead.")
    _check_reason(session, body, made, decision)

    before = {"decision": made.decision.value, "payable": made.payable, "run": run.number}
    if claim.status is ClaimStatus.DECIDED and earlier:
        before |= {
            "decision": earlier.decision.value,
            "payable": earlier.payable,
            "decision_version": earlier.version,
        }
    claim.version += 1
    claim.status = ClaimStatus.DECIDED
    claim.decided_at = claim.decided_at or func.now()
    claim.assigned_to = claim.assigned_to or officer.id
    row = OfficerDecision(
        claim_id=claim.id,
        version=claim.version,
        adjudication_id=made.id,
        officer_id=officer.id,
        action=body.action,
        decision=decision,
        payable=payable,
        reason=body.reason or None,
        line_changes=changes,
    )
    session.add(row)
    to_core = workbench.goes_to_core(claim, cfg)
    if to_core:
        outbox.queue_decision(session, row)
    record(
        session,
        "claim.decided",
        actor=user(officer.id),
        claim_id=claim.id,
        before=before,
        after={
            "decision_version": claim.version,
            "action": body.action.value,
            "decision": decision.value,
            "payable": payable,
            "reason": row.reason,
            "line_changes": changes,
            "sent_to_core": to_core,
        },
        ruleset_version=made.ruleset_version,
    )


def _check_may_decide(
    claim: Claim, officer: User, body: DecisionIn, earlier: OfficerDecision | None
) -> None:
    if claim.status is ClaimStatus.DECIDED:
        if body.action is OfficerAction.APPROVE:
            raise HTTPException(409, "This claim is already decided.")
        if earlier and not workbench.may_change(earlier, officer):
            raise HTTPException(403, "Only the officer who decided it or an admin can change it.")
        return
    if claim.status is not ClaimStatus.READY:
        raise HTTPException(409, "This claim is not ready for a decision.")
    if claim.assigned_to not in (None, officer.id):
        raise HTTPException(409, "Another officer has this claim.")


def _changed(body: DecisionIn, made: AdjudicationRow) -> tuple[Decision, int, list[dict[str, Any]]]:
    """The officer's own result. Checked for mistakes, not worked out again."""
    decision, payable = body.decision, body.payable_amount
    if decision is None:
        raise HTTPException(422, "Choose a decision.")
    if payable is None:
        raise HTTPException(422, "Give the payable amount.")
    if decision is Decision.REJECT and payable:
        raise HTTPException(422, "Reject means that nothing is paid.")
    if decision in PAYS and not payable:
        raise HTTPException(422, "To pay nothing, reject the claim or send it back.")
    # Billed is 0 when the bill could not be read. The officer then goes by the scan.
    if made.billed and payable > made.billed:
        raise HTTPException(422, "The payable amount is more than what was billed.")
    lines = [TraceRow.model_validate(row) for row in made.trace["lines"]]
    amounts = [line.payable for line in lines]
    changes: list[dict[str, Any]] = []
    for change in body.line_overrides:
        if change.line >= len(lines):
            raise HTTPException(422, "There is no such bill line.")
        line = lines[change.line]
        if any(done["line"] == change.line for done in changes):
            raise HTTPException(422, f"{line.label} is changed twice.")
        if change.payable > line.billed:
            raise HTTPException(422, f"{line.label}: more than what was billed for it.")
        amounts[change.line] = change.payable
        changes.append(
            {
                "line": change.line,
                "label": line.label,
                "billed": str(line.billed),
                "before": str(line.payable),
                "after": str(change.payable),
            }
        )
    if changes and payable > sum(amounts):
        raise HTTPException(422, "The payable amount is more than the lines add up to.")
    return decision, payable, changes


def _check_reason(
    session: Session, body: DecisionIn, made: AdjudicationRow, decision: Decision
) -> None:
    if len(body.reason or "") >= MIN_REASON:
        return
    if body.action is OfficerAction.OVERRIDE:
        raise HTTPException(422, f"Give a reason of at least {MIN_REASON} characters.")
    flagged = made.trace["fraud_flags"] or session.scalar(
        select(FindingRow.id)
        .where(FindingRow.run_id == made.run_id, FindingRow.severity == Severity.FLAG)
        .limit(1)
    )
    if flagged and decision in PAYS:
        needs = f"at least {MIN_REASON} characters"
        raise HTTPException(422, f"This claim has a fraud flag. Give a reason to pay it, {needs}.")


@router.post("/claims/{claim_id}/core/retry", status_code=204)
def retry_core(claim_id: UUID, session: Tx, officer: Officer, cfg: Config) -> None:
    if not cfg.core_submit_enabled:
        raise HTTPException(409, "Sending to the core is switched off.")
    claim = locked_claim(session, claim_id)
    submission = workbench.latest_submission(session, claim)
    if submission is None:
        raise HTTPException(409, "Nothing was sent to the core for this claim.")
    try:
        outbox.retry_failed(session, submission.id, actor=user(officer.id))
    except outbox.CannotRetry:
        raise HTTPException(409, "Only a decision that failed can be sent again.") from None


@router.get("/claims/{claim_id}/audit")
def audit(
    claim_id: UUID, session: Tx, _officer: Officer, response: Response, download: bool = False
) -> dict[str, Any]:
    claim = session.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(404, "There is no such claim.")
    if download:
        response.headers["Content-Disposition"] = f'attachment; filename="audit-{claim.id}.json"'
    return reports.audit(session, claim)


@router.get("/overrides")
def overrides(session: Tx, _officer: Officer) -> dict[str, Any]:
    return {"overrides": reports.overrides(session)}


@router.get("/metrics")
def metrics(session: Tx, _officer: Officer, include_eval: bool = False) -> dict[str, Any]:
    return reports.metrics(session, include_eval=include_eval)
