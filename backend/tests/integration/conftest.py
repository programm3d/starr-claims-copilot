"""Real Postgres. Each test gets its own database, copied from a migrated template."""

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.db.migrate import migrate
from app.db.models import Claim, ClaimSource


def _admin() -> Engine:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail("TEST_DATABASE_URL is not set. Run: docker compose run --rm tools pytest")
    return create_engine(url, isolation_level="AUTOCOMMIT")


@pytest.fixture(scope="session")
def template() -> Iterator[str]:
    admin, name = _admin(), f"test_{uuid4().hex}"
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
        engine = create_engine(make_url(os.environ["TEST_DATABASE_URL"]).set(database=name))
        migrate(engine)
        engine.dispose()
        yield name
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


@pytest.fixture
def engine(template: str) -> Iterator[Engine]:
    admin, name = _admin(), f"test_{uuid4().hex}"
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name} TEMPLATE {template}"))
        engine = create_engine(
            make_url(os.environ["TEST_DATABASE_URL"]).set(database=name), pool_size=20
        )
        yield engine
        engine.dispose()
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


@pytest.fixture
def claim(engine: Engine) -> Claim:
    row = Claim(external_id="C1", policy_number="STH1", source=ClaimSource.UPLOAD)
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add(row)
    return row
