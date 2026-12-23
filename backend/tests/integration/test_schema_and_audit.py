import threading
from datetime import date

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.audit.log import record
from app.db.migrate import migrate
from app.db.models import AuditEvent, Base, BillIndexRow, Claim, ClaimSource, Run


def test_migrations_match_the_models(engine: Engine) -> None:
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_migrating_again_or_at_the_same_time_is_safe(engine: Engine) -> None:
    errors: list[Exception] = []

    def go() -> None:
        try:
            migrate(engine)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET actor = 'someone else'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
        "TRUNCATE claims CASCADE",
    ],
)
def test_audit_rows_cannot_be_changed(engine: Engine, claim: Claim, statement: str) -> None:
    with Session(engine) as session, session.begin():
        record(session, "claim.received", claim_id=claim.id, after={"files": 5})
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as connection:
        connection.execute(text(statement))
    with Session(engine) as session:
        event = session.scalars(select(AuditEvent)).one()
        assert (event.actor, event.action, event.after) == (
            "system",
            "claim.received",
            {"files": 5},
        )
        assert event.at.tzinfo is not None


def test_audit_rolls_back_with_the_change_it_describes(engine: Engine, claim: Claim) -> None:
    with pytest.raises(RuntimeError), Session(engine) as session, session.begin():
        record(session, "claim.decided", claim_id=claim.id)
        session.flush()
        raise RuntimeError
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def test_external_id_is_unique_and_values_are_checked(engine: Engine, claim: Claim) -> None:
    with pytest.raises(IntegrityError), Session(engine) as session, session.begin():
        session.add(Claim(external_id="C1", policy_number="X", source=ClaimSource.EVAL))
    with pytest.raises(IntegrityError, match="ck_claims_status"), engine.begin() as connection:
        connection.execute(text("UPDATE claims SET status = 'nonsense'"))


def test_run_numbers_and_bill_numbers_are_unique_per_claim(engine: Engine, claim: Claim) -> None:
    for _ in range(2):
        rows = (
            Run(claim_id=claim.id, number=1, request_hash="h"),
            BillIndexRow(
                claim_id=claim.id,
                bill_no="B/1",
                policy_number="STH1",
                admitted=date(2026, 10, 1),
                received_at=claim.received_at,
            ),
        )
        for row in rows:
            session = Session(engine)
            session.add(row)
            try:
                session.commit()
                assert _ == 0
            except IntegrityError:
                assert _ == 1
            finally:
                session.close()
