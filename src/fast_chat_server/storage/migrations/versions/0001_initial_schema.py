"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-04 04:16:44.567165
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "remote_server_keys",
        sa.Column("server_name", sa.String(length=255), nullable=False),
        sa.Column("key_id", sa.String(length=255), nullable=False),
        sa.Column("verify_key", sa.String(length=64), nullable=False),
        sa.Column("valid_until_ts", sa.BigInteger(), nullable=False),
        sa.Column("expired_ts", sa.BigInteger(), nullable=True),
        sa.Column("fetched_from", sa.String(length=255), nullable=False),
        sa.Column("fetched_ts", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("server_name", "key_id", name=op.f("pk_remote_server_keys")),
    )
    op.create_table(
        "rooms",
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("room_version", sa.String(length=32), nullable=False),
        sa.Column("creator", sa.String(length=255), nullable=True),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("room_id", name=op.f("pk_rooms")),
    )
    op.create_table(
        "stream_positions",
        sa.Column("stream_name", sa.String(length=64), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("stream_name", name=op.f("pk_stream_positions")),
    )
    op.create_table(
        "users",
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("avatar_url", sa.Text(), nullable=True),
        sa.Column("user_type", sa.String(length=32), nullable=True),
        sa.Column("is_admin", sa.Boolean(), nullable=False),
        sa.Column("is_deactivated", sa.Boolean(), nullable=False),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_users")),
    )
    op.create_table(
        "current_state_events",
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("type", sa.String(length=255), nullable=False),
        sa.Column("state_key", sa.String(length=255), nullable=False),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("membership", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(
            ["room_id"], ["rooms.room_id"], name=op.f("fk_current_state_events_room_id_rooms")
        ),
        sa.PrimaryKeyConstraint(
            "room_id", "type", "state_key", name=op.f("pk_current_state_events")
        ),
    )
    op.create_table(
        "devices",
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("device_id", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("last_seen_ts", sa.BigInteger(), nullable=True),
        sa.Column("last_seen_ip", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"], name=op.f("fk_devices_user_id_users")
        ),
        sa.PrimaryKeyConstraint("user_id", "device_id", name=op.f("pk_devices")),
    )
    op.create_table(
        "events",
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("type", sa.String(length=255), nullable=False),
        sa.Column("state_key", sa.String(length=255), nullable=True),
        sa.Column("sender", sa.String(length=255), nullable=False),
        sa.Column("origin_server_ts", sa.BigInteger(), nullable=False),
        sa.Column("depth", sa.BigInteger(), nullable=False),
        sa.Column("stream_ordering", sa.BigInteger(), nullable=False),
        sa.Column("json", sa.Text(), nullable=False),
        sa.Column("outlier", sa.Boolean(), nullable=False),
        sa.Column("rejected_reason", sa.Text(), nullable=True),
        sa.Column("redacted_by", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(
            ["room_id"], ["rooms.room_id"], name=op.f("fk_events_room_id_rooms")
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_events")),
        sa.UniqueConstraint("stream_ordering", name=op.f("uq_events_stream_ordering")),
    )
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.create_index("ix_events_room_depth", ["room_id", "depth"], unique=False)
        batch_op.create_index("ix_events_room_stream", ["room_id", "stream_ordering"], unique=False)

    op.create_table(
        "room_forward_extremities",
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["room_id"], ["rooms.room_id"], name=op.f("fk_room_forward_extremities_room_id_rooms")
        ),
        sa.PrimaryKeyConstraint("room_id", "event_id", name=op.f("pk_room_forward_extremities")),
    )
    op.create_table(
        "user_external_ids",
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"], name=op.f("fk_user_external_ids_user_id_users")
        ),
        sa.PrimaryKeyConstraint("provider", "subject", name=op.f("pk_user_external_ids")),
    )
    with op.batch_alter_table("user_external_ids", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_user_external_ids_user_id"), ["user_id"], unique=False)

    op.create_table(
        "event_auth",
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("auth_event_id", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["events.event_id"],
            name=op.f("fk_event_auth_event_id_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("event_id", "auth_event_id", name=op.f("pk_event_auth")),
    )
    op.create_table(
        "event_edges",
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("prev_event_id", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["events.event_id"],
            name=op.f("fk_event_edges_event_id_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("event_id", "prev_event_id", name=op.f("pk_event_edges")),
    )
    with op.batch_alter_table("event_edges", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_event_edges_prev_event_id"), ["prev_event_id"], unique=False
        )

    op.create_table(
        "refresh_tokens",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("device_id", sa.String(length=255), nullable=False),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.Column("next_token_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id", "device_id"],
            ["devices.user_id", "devices.device_id"],
            name=op.f("fk_refresh_tokens_user_id_devices"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refresh_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_refresh_tokens_token_hash")),
    )
    with op.batch_alter_table("refresh_tokens", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_refresh_tokens_user_id"), ["user_id"], unique=False)

    op.create_table(
        "room_memberships",
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("sender", sa.String(length=255), nullable=False),
        sa.Column("membership", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["events.event_id"],
            name=op.f("fk_room_memberships_event_id_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_room_memberships")),
    )
    with op.batch_alter_table("room_memberships", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_room_memberships_room_id"), ["room_id"], unique=False)
        batch_op.create_index("ix_room_memberships_user_room", ["user_id", "room_id"], unique=False)

    op.create_table(
        "access_tokens",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("device_id", sa.String(length=255), nullable=False),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.Column("expires_ts", sa.BigInteger(), nullable=True),
        sa.Column("refresh_token_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["refresh_token_id"],
            ["refresh_tokens.id"],
            name=op.f("fk_access_tokens_refresh_token_id_refresh_tokens"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "device_id"],
            ["devices.user_id", "devices.device_id"],
            name=op.f("fk_access_tokens_user_id_devices"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_access_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_access_tokens_token_hash")),
    )
    with op.batch_alter_table("access_tokens", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_access_tokens_user_id"), ["user_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("access_tokens", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_access_tokens_user_id"))

    op.drop_table("access_tokens")
    with op.batch_alter_table("room_memberships", schema=None) as batch_op:
        batch_op.drop_index("ix_room_memberships_user_room")
        batch_op.drop_index(batch_op.f("ix_room_memberships_room_id"))

    op.drop_table("room_memberships")
    with op.batch_alter_table("refresh_tokens", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_refresh_tokens_user_id"))

    op.drop_table("refresh_tokens")
    with op.batch_alter_table("event_edges", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_event_edges_prev_event_id"))

    op.drop_table("event_edges")
    op.drop_table("event_auth")
    with op.batch_alter_table("user_external_ids", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_external_ids_user_id"))

    op.drop_table("user_external_ids")
    op.drop_table("room_forward_extremities")
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.drop_index("ix_events_room_stream")
        batch_op.drop_index("ix_events_room_depth")

    op.drop_table("events")
    op.drop_table("devices")
    op.drop_table("current_state_events")
    op.drop_table("users")
    op.drop_table("stream_positions")
    op.drop_table("rooms")
    op.drop_table("remote_server_keys")
