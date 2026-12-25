"""The officer's workbench: the queue, one claim with its evidence, and new uploads."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import workbench
from app.api.sessions import Config, Db, Officer
from app.audit.log import record, user
from app.db.models import AuditEvent, Claim, ClaimSource, ClaimStatus, Page, Role, RunStatus
from app.domain.models import Decision
from app.extraction.files import MAX_FILE_BYTES, UnreadableFile, sniff
from app.intake import StoredFile, process_again, receive_upload
from app.storage import Storage

MAX_FILES = 40
VIEW_AGAIN_AFTER = timedelta(hours=1)
"""The page reloads itself while a claim is processed. That is one view, not fifty."""

router = APIRouter(prefix="/api")


def transaction(engine: Db) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session


# Closed before the answer goes out, so a reader never misses what they just saved.
Tx = Annotated[Session, Depends(transaction, scope="function")]


def storage(settings: Config) -> Storage:
    return Storage(settings.storage_dir)


Files = Annotated[Storage, Depends(storage)]


@router.get("/claims")
def queue(
    session: Tx,
    officer: Officer,
    status: ClaimStatus | None = None,
    include_decided: bool = False,
    decision: Decision | None = None,
    flagged: bool | None = None,
    source: ClaimSource | None = None,
    mine: bool = False,
    q: Annotated[str, Query(max_length=100)] = "",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
) -> dict[str, Any]:
    return workbench.queue(
        session,
        status=status,
        include_decided=include_decided,
        decision=decision,
        flagged=flagged,
        source=source,
        assigned_to=officer.id if mine else None,
        q=q.strip(),
        page=page,
    )


@router.post("/claims", status_code=201)
def upload(
    session: Tx,
    officer: Officer,
    files_store: Files,
    policy_number: Annotated[
        str,
        StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=200),
        Form(),
    ],
    files: Annotated[list[UploadFile], File()],
    network: Annotated[bool | None, Form()] = None,
) -> dict[str, str]:
    if len(files) > MAX_FILES:
        raise HTTPException(422, f"At most {MAX_FILES} files can be sent at once.")
    stored = []
    for file in files:
        name = file.filename or "file"
        data = file.file.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise HTTPException(422, f"{name} is larger than {MAX_FILE_BYTES // 2**20} MB.")
        try:
            stored.append(StoredFile(files_store.put(data), name, sniff(data)))
        except UnreadableFile as exc:
            raise HTTPException(422, f"{name} cannot be used: {exc}.") from exc
    claim_id = receive_upload(
        session,
        policy_number=policy_number,
        files=stored,
        network=network,
        actor=user(officer.id),
    )
    return {"id": str(claim_id)}


@router.post("/claims/next")
def next_claim(session: Tx, officer: Officer) -> dict[str, str | None]:
    """Takes the oldest claim that waits for an officer. Two officers never get the same one."""
    claim = session.scalars(
        select(Claim)
        .where(Claim.status == ClaimStatus.READY, Claim.assigned_to.is_(None))
        .order_by(Claim.received_at, Claim.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if claim is None:
        return {"id": None}
    _assign(session, claim, officer.id)
    return {"id": str(claim.id)}


@router.get("/claims/{claim_id}")
def case(claim_id: UUID, session: Tx, officer: Officer, settings: Config) -> dict[str, Any]:
    claim = session.get(Claim, claim_id)
    if claim is None or claim.source is ClaimSource.SEED:
        raise HTTPException(404, "There is no such claim.")
    me = user(officer.id)
    seen = session.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.claim_id == claim.id,
            AuditEvent.actor == me,
            AuditEvent.action == "claim.viewed",
            AuditEvent.at > func.now() - VIEW_AGAIN_AFTER,
        )
        .limit(1)
    )
    if not seen:
        record(session, "claim.viewed", actor=me, claim_id=claim.id)
    return workbench.case(session, claim, officer) | {
        "sends_to_core": workbench.goes_to_core(claim, settings)
    }


@router.post("/claims/{claim_id}/claim", status_code=204)
def take(claim_id: UUID, session: Tx, officer: Officer) -> None:
    claim = locked_claim(session, claim_id)
    if claim.assigned_to == officer.id:
        return
    if claim.assigned_to:
        raise HTTPException(409, "Another officer has this claim.")
    if claim.status is ClaimStatus.DECIDED:
        raise HTTPException(409, "This claim is already decided.")
    _assign(session, claim, officer.id)


@router.delete("/claims/{claim_id}/claim", status_code=204)
def release(claim_id: UUID, session: Tx, officer: Officer) -> None:
    """Puts it back in the queue. An admin can do this for an officer who is away."""
    claim = locked_claim(session, claim_id)
    if claim.assigned_to is None:
        return
    if claim.assigned_to != officer.id and officer.role is not Role.ADMIN:
        raise HTTPException(403, "Only its officer or an admin can put this claim back.")
    before = {"assigned_to": str(claim.assigned_to)}
    claim.assigned_to = None
    record(session, "claim.released", actor=user(officer.id), claim_id=claim.id, before=before)


@router.post("/claims/{claim_id}/reprocess", status_code=204)
def reprocess(claim_id: UUID, session: Tx, officer: Officer) -> None:
    claim = locked_claim(session, claim_id)
    if claim.status is ClaimStatus.DECIDED:
        raise HTTPException(409, "This claim is already decided.")
    if claim.assigned_to not in (None, officer.id):
        raise HTTPException(409, "Another officer has this claim.")
    latest = workbench.latest_run(session, claim)
    if latest.status not in (RunStatus.READY, RunStatus.FAILED):
        raise HTTPException(409, "This claim is being processed already.")
    process_again(session, claim, latest, actor=user(officer.id))


@router.get("/pages/{page_id}/image")
def page_image(page_id: UUID, session: Tx, _officer: Officer, files_store: Files) -> Response:
    page = session.get(Page, page_id)
    if page is None:
        raise HTTPException(404, "There is no such page.")
    return Response(
        files_store.get(page.image_key),
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


def locked_claim(session: Session, claim_id: UUID) -> Claim:
    claim = session.get(Claim, claim_id, with_for_update=True)
    if claim is None or claim.source is ClaimSource.SEED:
        raise HTTPException(404, "There is no such claim.")
    return claim


def _assign(session: Session, claim: Claim, officer_id: UUID) -> None:
    claim.assigned_to = officer_id
    record(session, "claim.taken", actor=user(officer_id), claim_id=claim.id)
