"""Database engine."""

from functools import lru_cache

from sqlalchemy import Engine, create_engine, text

from app.settings import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        get_settings().database_url,
        pool_pre_ping=True,
        pool_size=10,
        connect_args={"connect_timeout": 3},
    )


def ping(engine: Engine) -> None:
    """Raise if the database cannot answer."""
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
