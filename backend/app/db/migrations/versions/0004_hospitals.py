"""hospitals, and who said whether a claim's hospital is in the network"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "hospitals",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("network", sa.Boolean(), nullable=False),
        sa.Column("set_by", sa.Uuid(), nullable=False),
        sa.Column(
            "set_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["set_by"], ["users.id"], name=op.f("fk_hospitals_set_by_users")),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_hospitals")),
    )
    op.add_column("claims", sa.Column("network_source", sa.String(length=40), nullable=True))
    op.create_check_constraint(
        op.f("ck_claims_network_source"),
        "claims",
        "network_source IN ('request', 'hospital', 'officer')",
    )
    op.execute(
        "UPDATE claims SET network_source = CASE source WHEN 'upload' THEN 'officer' "
        "ELSE 'request' END WHERE network IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("claims", "network_source")
    op.drop_table("hospitals")
