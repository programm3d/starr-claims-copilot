"""what a run found, and how a page was turned"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column("runs", sa.Column("problems", JSONB, server_default="[]", nullable=False))
    op.add_column("runs", sa.Column("facts", JSONB, nullable=True))
    op.add_column("runs", sa.Column("policy", JSONB, nullable=True))
    op.add_column(
        "pages", sa.Column("quarter_turns", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("pages", sa.Column("tilt", sa.Float(), server_default="0", nullable=False))


def downgrade() -> None:
    for table, column in (
        ("pages", "tilt"),
        ("pages", "quarter_turns"),
        ("runs", "policy"),
        ("runs", "facts"),
        ("runs", "problems"),
    ):
        op.drop_column(table, column)
