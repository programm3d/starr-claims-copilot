"""Looking back: a claim's audit trail, what officers changed, and how the work is going."""

from collections import Counter
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from app.audit.log import user
from app.db.models import (
    AdjudicationRow,
    AuditEvent,
    Claim,
    ClaimSource,
    Job,
    JobState,
    OfficerAction,
    OfficerDecision,
    Run,
    User,
)
from app.domain.models import Decision
from app.jobs.queue import oldest_waiting_seconds

MAX_OVERRIDES = 200


def audit(session: Session, claim: Claim) -> dict[str, Any]:
    """Everything that was recorded about a claim, oldest first."""
    names = {user(row.id): row.display_name for row in session.scalars(select(User))}
    rows = session.scalars(
        select(AuditEvent).where(AuditEvent.claim_id == claim.id).order_by(AuditEvent.id)
    )
    return {
        "claim_id": claim.external_id,
        "events": [
            {
                "id": row.id,
                "at": row.at.isoformat(),
                "actor": names.get(row.actor, row.actor),
                "actor_id": row.actor,
                "action": row.action,
                "before": row.before,
                "after": row.after,
                "ruleset_version": row.ruleset_version,
                "model_id": row.model_id,
                "prompt_version": row.prompt_version,
            }
            for row in rows
        ],
    }


def overrides(session: Session) -> list[dict[str, Any]]:
    """The newest first. Each one may point to a mistake in the rules or in the reading."""
    rows = session.execute(
        select(OfficerDecision, AdjudicationRow, Claim, User.display_name)
        .join(AdjudicationRow, OfficerDecision.adjudication_id == AdjudicationRow.id)
        .join(Claim, OfficerDecision.claim_id == Claim.id)
        .join(User, OfficerDecision.officer_id == User.id)
        .where(OfficerDecision.action == OfficerAction.OVERRIDE)
        .order_by(OfficerDecision.created_at.desc())
        .limit(MAX_OVERRIDES)
    )
    return [
        {
            "id": str(claim.id),
            "claim_id": claim.external_id,
            "source": claim.source.value,
            "at": made.created_at.isoformat(),
            "officer": officer,
            "recommended": {"decision": was.decision.value, "payable": str(was.payable)},
            "final": {"decision": made.decision.value, "payable": str(made.payable)},
            "lines_changed": len(made.line_changes),
            "reason": made.reason,
        }
        for made, was, claim, officer in rows
    ]


def _spread(value: Any) -> tuple[ColumnElement[Any], ColumnElement[Any]]:
    return (
        func.percentile_cont(0.5).within_group(value),
        func.percentile_cont(0.9).within_group(value),
    )


def _seconds(start: Any, end: Any) -> ColumnElement[Any]:
    return func.extract("epoch", end - start)


def metrics(session: Session, *, include_eval: bool) -> dict[str, Any]:
    """Test claims are left out unless asked for, or the turnaround would mean nothing."""
    sources = [ClaimSource.UPLOAD, *([ClaimSource.EVAL] if include_eval else [])]
    counted = Claim.source.in_(sources)
    # Not `received_at`: a pack claim that is sent again keeps the date it was seeded with.
    arrived = select(func.min(Run.created_at)).where(Run.claim_id == Claim.id).scalar_subquery()
    decided = _seconds(arrived, Claim.decided_at)
    ready = _seconds(arrived, Claim.ready_at)
    received, done, *times = session.execute(
        select(func.count(), func.count(Claim.decided_at), *_spread(decided), *_spread(ready))
        .select_from(Claim)
        .where(counted)
    ).one()
    decisions = _final_decisions(session, counted)
    accepted = sum(made.action is OfficerAction.APPROVE for made, _ in decisions)
    changes = Counter(
        (was.decision.value, made.decision.value)
        for made, was in decisions
        if made.action is OfficerAction.OVERRIDE
    )
    flagged = [made.decision for made, was in decisions if was.trace["fraud_flags"]]
    jobs = select(Job).join(Claim, Job.claim_id == Claim.id).where(counted)
    cost, claims = session.execute(
        jobs.with_only_columns(func.sum(Job.cost_inr), func.count(Job.claim_id.distinct()))
    ).one()
    waiting = session.scalar(select(func.count()).where(Job.state == JobState.QUEUED))
    return {
        "include_eval": include_eval,
        "received": received,
        "decided": done,
        "turnaround_seconds": {"median": _number(times[0]), "p90": _number(times[1])},
        "ready_seconds": {"median": _number(times[2]), "p90": _number(times[3])},
        "accepted_share": accepted / len(decisions) if decisions else None,
        "overrides": [
            {"from": was, "to": now, "count": count} for (was, now), count in changes.most_common()
        ],
        "flags": {
            "paid": sum(d in (Decision.APPROVE, Decision.PARTIAL) for d in flagged),
            "rejected": flagged.count(Decision.REJECT),
            "query": flagged.count(Decision.QUERY),
        },
        "steps": _steps(session, counted),
        "waiting_jobs": waiting,
        "oldest_waiting_seconds": oldest_waiting_seconds(session),
        "cost_inr_per_claim": str((cost / claims).quantize(Decimal("0.01"))) if claims else None,
    }


def _number(value: Any) -> float | None:
    return None if value is None else round(float(value), 1)


def _final_decisions(
    session: Session, counted: ColumnElement[bool]
) -> list[tuple[OfficerDecision, AdjudicationRow]]:
    """One for each claim: the newest."""
    rows = session.execute(
        select(OfficerDecision, AdjudicationRow)
        .join(AdjudicationRow, OfficerDecision.adjudication_id == AdjudicationRow.id)
        .join(Claim, OfficerDecision.claim_id == Claim.id)
        .where(counted)
        .order_by(OfficerDecision.claim_id, OfficerDecision.version)
    )
    newest: dict[UUID, tuple[OfficerDecision, AdjudicationRow]] = {
        made.claim_id: (made, was) for made, was in rows
    }
    return list(newest.values())


def _steps(session: Session, counted: ColumnElement[bool]) -> list[dict[str, Any]]:
    finished = Job.state.in_([JobState.DONE, JobState.FAILED])
    rows = session.execute(
        select(
            Job.step,
            func.count(),
            func.count().filter(Job.state == JobState.FAILED),
            *_spread(Job.duration_ms),
        )
        .join(Claim, Job.claim_id == Claim.id)
        .where(counted, finished)
        .group_by(Job.step)
        .order_by(func.min(Job.id))
    )
    return [
        {
            "step": step,
            "count": count,
            "failed": failed,
            "median_ms": _number(median),
            "p90_ms": _number(p90),
        }
        for step, count, failed, median, p90 in rows
    ]
