"""How a claim enters the pipeline."""

import hashlib
import json
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit.log import record
from app.db.models import Claim, ClaimSource, ClaimStatus, Run, RunStatus
from app.jobs.pipeline import DOWNLOAD
from app.jobs.queue import enqueue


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
    latest = session.scalar(
        select(Run).where(Run.claim_id == claim.id).order_by(Run.number.desc()).limit(1)
    )
    if latest and latest.request_hash == request_hash and latest.status is not RunStatus.FAILED:
        return latest.id

    claim.policy_number, claim.network, claim.source = policy_number, network, source
    claim.status, claim.ready_at = ClaimStatus.QUEUED, None
    run = Run(
        claim_id=claim.id,
        number=latest.number + 1 if latest else 1,
        request_hash=request_hash,
        file_urls=list(urls),
    )
    session.add(run)
    session.flush()
    after = {"run": run.number, "source": source.value, "files": len(urls)}
    record(session, "claim.received", claim_id=claim.id, after=after)
    enqueue(session, DOWNLOAD, claim_id=claim.id, run_id=run.id, max_attempts=3)
    return run.id
