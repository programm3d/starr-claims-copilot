"""How a claim enters the pipeline."""

import hashlib
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit.log import SYSTEM, record
from app.db.models import (
    Claim,
    ClaimSource,
    ClaimStatus,
    Document,
    NetworkSource,
    Run,
    RunStatus,
)
from app.jobs.pipeline import CLASSIFY, DOWNLOAD
from app.jobs.queue import enqueue


@dataclass(frozen=True)
class StoredFile:
    key: str
    name: str
    mime: str


class NotYours(Exception):
    """The claim came from an officer, and this request did not."""


def start_run(
    session: Session,
    *,
    external_id: str,
    policy_number: str,
    urls: Sequence[str],
    network: bool | None,
    source: ClaimSource,
) -> UUID:
    """The run for this request. The same request again gives the same run, unless it failed."""
    body = json.dumps([policy_number, list(urls), network], separators=(",", ":"))
    request_hash = hashlib.sha256(body.encode()).hexdigest()
    session.execute(
        insert(Claim)
        .values(external_id=external_id, policy_number=policy_number, source=source)
        .on_conflict_do_nothing(index_elements=[Claim.external_id])
    )
    # Locked, so two requests at once cannot both start a run.
    claim = session.scalars(
        select(Claim).where(Claim.external_id == external_id).with_for_update()
    ).one()
    if claim.source is ClaimSource.UPLOAD:
        # The test hook needs no login, so it must never change an officer's claim.
        raise NotYours
    latest = session.scalar(
        select(Run).where(Run.claim_id == claim.id).order_by(Run.number.desc()).limit(1)
    )
    if latest and latest.request_hash == request_hash and latest.status is not RunStatus.FAILED:
        return latest.id

    claim.policy_number, claim.network, claim.source = policy_number, network, source
    claim.network_source = None if network is None else NetworkSource.REQUEST
    run = _new_run(session, claim, latest, request_hash=request_hash, urls=urls)
    _begin(session, claim, run, DOWNLOAD, "claim.received", files=len(urls))
    return run.id


def receive_upload(
    session: Session,
    *,
    policy_number: str,
    files: Sequence[StoredFile],
    network: bool | None,
    actor: str,
) -> UUID:
    """A claim sent by an officer. Its files are stored already. Returns the claim's id."""
    claim = Claim(
        external_id=f"UP-{secrets.token_hex(4).upper()}",
        policy_number=policy_number,
        network=network,
        network_source=None if network is None else NetworkSource.OFFICER,
        source=ClaimSource.UPLOAD,
    )
    session.add(claim)
    session.flush()
    body = json.dumps([policy_number, [file.key for file in files], network])
    request_hash = hashlib.sha256(body.encode()).hexdigest()
    run = _new_run(session, claim, None, request_hash=request_hash, urls=())
    session.add_all(
        Document(
            run_id=run.id,
            position=position,
            sha256=file.key,
            storage_key=file.key,
            original_name=file.name,
            mime=file.mime,
        )
        for position, file in enumerate(files, 1)
    )
    _begin(session, claim, run, CLASSIFY, "claim.received", files=len(files), actor=actor)
    return claim.id


def process_again(session: Session, claim: Claim, latest: Run, *, actor: str) -> None:
    """A new run with the same files. The caller holds the lock on `claim`."""
    run = _new_run(session, claim, latest, request_hash=latest.request_hash, urls=latest.file_urls)
    stored = session.scalars(select(Document).where(Document.run_id == latest.id)).all()
    # A link may have expired by now, so files that we already have are not fetched again.
    complete = bool(stored) and len(stored) >= len(latest.file_urls)
    if complete:
        session.add_all(
            Document(
                run_id=run.id,
                position=old.position,
                sha256=old.sha256,
                storage_key=old.storage_key,
                original_name=old.original_name,
                mime=old.mime,
            )
            for old in stored
        )
    step = CLASSIFY if complete else DOWNLOAD
    files = len(stored) if complete else len(latest.file_urls)
    _begin(session, claim, run, step, "claim.reprocessed", files=files, actor=actor)


def _new_run(
    session: Session, claim: Claim, latest: Run | None, *, request_hash: str, urls: Sequence[str]
) -> Run:
    claim.status, claim.ready_at = ClaimStatus.QUEUED, None
    claim.version = Claim.version + 1  # what an officer has on screen is out of date
    run = Run(
        claim_id=claim.id,
        number=latest.number + 1 if latest else 1,
        request_hash=request_hash,
        file_urls=list(urls),
    )
    session.add(run)
    session.flush()
    return run


def _begin(
    session: Session,
    claim: Claim,
    run: Run,
    step: str,
    action: str,
    *,
    files: int,
    actor: str = SYSTEM,
) -> None:
    after = {"run": run.number, "source": claim.source.value, "files": files}
    record(session, action, actor=actor, claim_id=claim.id, after=after)
    enqueue(session, step, claim_id=claim.id, run_id=run.id, max_attempts=3)
