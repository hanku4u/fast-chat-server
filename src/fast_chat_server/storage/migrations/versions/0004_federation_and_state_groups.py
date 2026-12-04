"""federation and state groups

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-04 20:09:18.469724
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "federation_destinations",
        sa.Column("destination", sa.String(length=255), nullable=False),
        sa.Column("last_stream", sa.BigInteger(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("retry_after_ts", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("destination", name=op.f("pk_federation_destinations")),
    )
    op.create_table(
        "federation_inbound_txns",
        sa.Column("origin", sa.String(length=255), nullable=False),
        sa.Column("txn_id", sa.String(length=255), nullable=False),
        sa.Column("response", sa.Text(), nullable=False),
        sa.Column("received_ts", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("origin", "txn_id", name=op.f("pk_federation_inbound_txns")),
    )
    with op.batch_alter_table("federation_inbound_txns", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_federation_inbound_txns_received_ts"), ["received_ts"], unique=False
        )

    op.create_table(
        "state_groups",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("prev_group", sa.BigInteger(), nullable=True),
        sa.Column("chain_length", sa.Integer(), nullable=False),
        sa.Column("delta", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_state_groups")),
    )
    with op.batch_alter_table("state_groups", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_state_groups_room_id"), ["room_id"], unique=False)

    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("state_group", sa.BigInteger(), nullable=True))
        batch_op.add_column(
            sa.Column("soft_failed", sa.Boolean(), nullable=False, server_default=sa.false())
        )

    with op.batch_alter_table("rooms", schema=None) as batch_op:
        batch_op.add_column(sa.Column("current_state_group", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("rooms", schema=None) as batch_op:
        batch_op.drop_column("current_state_group")

    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.drop_column("soft_failed")
        batch_op.drop_column("state_group")

    with op.batch_alter_table("state_groups", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_state_groups_room_id"))

    op.drop_table("state_groups")
    with op.batch_alter_table("federation_inbound_txns", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_federation_inbound_txns_received_ts"))

    op.drop_table("federation_inbound_txns")
    op.drop_table("federation_destinations")
