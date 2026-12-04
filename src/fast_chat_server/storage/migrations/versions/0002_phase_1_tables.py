"""phase 1 tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-04 04:25:11.736935
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "account_data",
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("type", sa.String(length=255), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("stream_id", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "room_id", "type", name=op.f("pk_account_data")),
    )
    with op.batch_alter_table("account_data", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_account_data_stream_id"), ["stream_id"], unique=False)

    op.create_table(
        "filters",
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("filter_id", sa.String(length=64), nullable=False),
        sa.Column("json", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "filter_id", name=op.f("pk_filters")),
    )
    op.create_table(
        "media",
        sa.Column("media_id", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=255), nullable=False),
        sa.Column("upload_name", sa.Text(), nullable=True),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.Column("quarantined", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("media_id", name=op.f("pk_media")),
    )
    with op.batch_alter_table("media", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_media_user_id"), ["user_id"], unique=False)

    op.create_table(
        "receipts",
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("receipt_type", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("thread_id", sa.String(length=255), nullable=False),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("ts", sa.BigInteger(), nullable=False),
        sa.Column("stream_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["room_id"], ["rooms.room_id"], name=op.f("fk_receipts_room_id_rooms")
        ),
        sa.PrimaryKeyConstraint(
            "room_id", "receipt_type", "user_id", "thread_id", name=op.f("pk_receipts")
        ),
    )
    with op.batch_alter_table("receipts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_receipts_stream_id"), ["stream_id"], unique=False)

    op.create_table(
        "room_aliases",
        sa.Column("room_alias", sa.String(length=255), nullable=False),
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("creator", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["room_id"], ["rooms.room_id"], name=op.f("fk_room_aliases_room_id_rooms")
        ),
        sa.PrimaryKeyConstraint("room_alias", name=op.f("pk_room_aliases")),
    )
    with op.batch_alter_table("room_aliases", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_room_aliases_room_id"), ["room_id"], unique=False)

    op.create_table(
        "event_txn_ids",
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("device_id", sa.String(length=255), nullable=False),
        sa.Column("txn_id", sa.String(length=255), nullable=False),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["events.event_id"],
            name=op.f("fk_event_txn_ids_event_id_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "device_id", "txn_id", name=op.f("pk_event_txn_ids")),
    )
    with op.batch_alter_table("event_txn_ids", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_event_txn_ids_event_id"), ["event_id"], unique=False)

    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("replaces_state", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.drop_column("replaces_state")

    with op.batch_alter_table("event_txn_ids", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_event_txn_ids_event_id"))

    op.drop_table("event_txn_ids")
    with op.batch_alter_table("room_aliases", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_room_aliases_room_id"))

    op.drop_table("room_aliases")
    with op.batch_alter_table("receipts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_receipts_stream_id"))

    op.drop_table("receipts")
    with op.batch_alter_table("media", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_media_user_id"))

    op.drop_table("media")
    op.drop_table("filters")
    with op.batch_alter_table("account_data", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_account_data_stream_id"))

    op.drop_table("account_data")
