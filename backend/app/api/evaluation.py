"""The graders' test hook. Its names and types are frozen: see ARCHITECTURE.md."""

from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.api.guard import MAX_FILES
from app.db.models import (
    AdjudicationRow,
    ClaimSource,
    ExtractedField,
    Run,
    RunStatus,
)
from app.db.session import get_engine
from app.intake import NotYours, start_run
from app.jobs.pipeline import OUTPUTS
from app.settings import Settings, get_settings
from app.workbench import claim_type

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def hook_enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.eval_hook_enabled:
        raise HTTPException(404)


router = APIRouter(prefix="/api/eval/claims", dependencies=[Depends(hook_enabled)])
Db = Annotated[Engine, Depends(get_engine)]


class ClaimIn(BaseModel):
    claim_id: Text
    policy_number: Text
    files: list[Annotated[str, StringConstraints(max_length=4000)]] = Field(max_length=MAX_FILES)
    network: bool | None = None


class Accepted(BaseModel):
    status_url: str


@router.post("")
def receive(
    body: ClaimIn, engine: Db, settings: Annotated[Settings, Depends(get_settings)]
) -> Accepted:
    with Session(engine) as session, session.begin():
        try:
            run_id = start_run(
                session,
                external_id=body.claim_id,
                policy_number=body.policy_number.upper(),
                urls=body.files,
                network=body.network,
                source=ClaimSource.EVAL,
            )
        except NotYours:
            message = "This number belongs to a claim that an officer added."
            raise HTTPException(409, message) from None
    base = settings.public_base_url.rstrip("/")
    return Accepted(status_url=f"{base}/api/eval/claims/{run_id}/status")


@router.get("/{run_id}/status")
def status(run_id: UUID, engine: Db) -> dict[str, Any]:
    with Session(engine) as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(404)
        answer: dict[str, Any] = {"status": run.status.value, "result": None}
        if run.status is RunStatus.FAILED:
            answer["error"] = run.error or "The claim could not be processed."
        if run.status is RunStatus.READY:
            answer["result"] = _result(session, run)
        return answer


def _result(session: Session, run: Run) -> dict[str, Any]:
    made = session.scalars(
        select(AdjudicationRow)
        .where(AdjudicationRow.run_id == run.id)
        .order_by(AdjudicationRow.id.desc())
        .limit(1)
    ).one()
    rows = session.execute(
        select(ExtractedField.name, ExtractedField.value).where(
            ExtractedField.run_id == run.id,
            ExtractedField.chosen,
            ExtractedField.name.in_(OUTPUTS),
        )
    )
    fields: dict[str, Any] = dict.fromkeys(OUTPUTS) | {name: value for name, value in rows}
    if fields["total_billed"] is not None:
        fields["total_billed"] = _number(Decimal(fields["total_billed"]))
    return {
        "decision": made.decision.value,
        "payable_amount": made.payable,
        "claim_type": claim_type(made),
        "fields": fields,
        "fraud_flags": made.trace["fraud_flags"],
        "policy_clauses": made.clauses,
        "lines": [
            {
                "item": row["label"],
                "billed": _number(Decimal(row["billed"])),
                "payable": _number(Decimal(row["payable"])),
                "clauses": row["clauses"],
                "reason": row["reason"],
            }
            for row in [*made.trace["lines"], *made.trace["adjustments"]]
        ],
    }


def _number(amount: Decimal) -> int | float:
    return int(amount) if amount == amount.to_integral_value() else float(amount)
