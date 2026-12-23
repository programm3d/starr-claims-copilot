from alembic import context
from sqlalchemy import Connection, create_engine

from app.db.models import Base
from app.settings import get_settings


def run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


given: Connection | None = context.config.attributes.get("connection")
if given is not None:
    run(given)
else:
    with create_engine(get_settings().database_url).connect() as own:
        run(own)
