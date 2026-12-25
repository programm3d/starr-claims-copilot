"""Records the claims pack's bills as already seen, so a claim that reuses one is flagged.

    python -m app.seed

Runs at every start of the API and changes nothing the second time. SEED_PACK=false turns it off.
A pack claim that is sent later under its own number is still judged on its own files: it only
keeps its place in the order, so the first user of a bill is never the one that is flagged.
"""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit.log import record
from app.db.models import BillIndexRow, Claim, ClaimSource, ClaimStatus
from app.db.session import get_engine
from app.settings import get_settings

log = logging.getLogger(__name__)
BILLS = Path(__file__).parent / "data" / "pack_bills.json"
FIRST_RECEIVED = datetime(2026, 12, 1, tzinfo=UTC)
"""Before any claim we can be sent."""


def seed_pack(engine: Engine) -> int:
    """Returns how many claims were new."""
    added = 0
    with Session(engine) as session, session.begin():
        for position, bill in enumerate(json.loads(BILLS.read_text("utf-8"))):
            received_at = FIRST_RECEIVED + timedelta(minutes=position)
            claim_id = session.scalar(
                insert(Claim)
                .values(
                    external_id=bill["claim_id"],
                    policy_number=bill["policy_number"],
                    source=ClaimSource.SEED,
                    status=ClaimStatus.DECIDED,
                    received_at=received_at,
                )
                .on_conflict_do_nothing(index_elements=[Claim.external_id])
                .returning(Claim.id)
            )
            if claim_id is None:
                continue
            added += 1
            session.add(
                BillIndexRow(
                    bill_no=bill["bill_no"],
                    claim_id=claim_id,
                    policy_number=bill["policy_number"],
                    admitted=date.fromisoformat(bill["admitted"]),
                    discharged=date.fromisoformat(bill["discharged"]),
                    line_total=Decimal(bill["line_total"]),
                    received_at=received_at,
                )
            )
            record(session, "claim.seeded", claim_id=claim_id)
    return added


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if get_settings().seed_pack:
        log.info("bills of the claims pack added: %s", seed_pack(get_engine()))
