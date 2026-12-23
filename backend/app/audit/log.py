"""Audit trail. Call `record` in the same transaction as the change it describes."""

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.db.models import AuditEvent

SYSTEM = "system"


def user(user_id: UUID) -> str:
    return f"user:{user_id}"


def record(
    session: Session,
    action: str,
    *,
    actor: str = SYSTEM,
    claim_id: UUID | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    ruleset_version: str | None = None,
    model_id: str | None = None,
    prompt_version: str | None = None,
) -> None:
    session.add(
        AuditEvent(
            actor=actor,
            claim_id=claim_id,
            action=action,
            before=before,
            after=after,
            ruleset_version=ruleset_version,
            model_id=model_id,
            prompt_version=prompt_version,
        )
    )
