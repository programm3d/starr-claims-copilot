"""Our copy of member records, so that the core is asked at most once a day per policy."""

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core_adapter.client import CorePolicy
from app.core_adapter.faults import CoreRefused
from app.db.models import PolicyRecord
from app.rules.ruleset import current_ruleset

MAX_AGE = timedelta(hours=24)


def cached(session: Session, number: str) -> PolicyRecord | None:
    """None if we have no copy from the last 24 hours. To refresh, skip this and fetch again."""
    return session.scalar(
        select(PolicyRecord).where(
            PolicyRecord.policy_number == number,
            PolicyRecord.fetched_at > func.now() - MAX_AGE,
        )
    )


def save(session: Session, policy: CorePolicy) -> None:
    values = {
        "plan": plan_name(policy),
        "member_name": policy.member_name,
        "age": policy.age,
        "date_of_birth": policy.date_of_birth,
        "sum_insured": policy.sum_insured,
        "first_start_date": policy.first_start,
        "fetched_at": func.now(),
    }
    session.execute(
        insert(PolicyRecord)
        .values(policy_number=policy.number, **values)
        .on_conflict_do_update(index_elements=[PolicyRecord.policy_number], set_=values)
    )


def plan_name(policy: CorePolicy) -> str:
    try:
        return current_ruleset().plan_for_core_code(policy.plan_code)
    except KeyError:
        raise CoreRefused(f"UNKNOWN_PLAN: {policy.plan_code}") from None
