"""agent runs

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-04 04:47:36.585292
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("agent_user_id", sa.String(length=255), nullable=False),
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("trigger_event_id", sa.String(length=255), nullable=False),
        sa.Column("requester", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=255), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=False),
        sa.Column("tool_calls", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.Column("finished_ts", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_agent_runs")),
    )
    with op.batch_alter_table("agent_runs", schema=None) as batch_op:
        batch_op.create_index(
            "ix_agent_runs_agent_created", ["agent_user_id", "created_ts"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_agent_runs_room_id"), ["room_id"], unique=False)

    op.create_table(
        "agent_pending_approvals",
        sa.Column("approval_event_id", sa.String(length=255), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("agent_user_id", sa.String(length=255), nullable=False),
        sa.Column("room_id", sa.String(length=255), nullable=False),
        sa.Column("requester", sa.String(length=255), nullable=False),
        sa.Column("trigger_event_id", sa.String(length=255), nullable=False),
        sa.Column("thread_root", sa.String(length=255), nullable=True),
        sa.Column("messages_json", sa.Text(), nullable=False),
        sa.Column("calls_json", sa.Text(), nullable=False),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["agent_runs.run_id"],
            name=op.f("fk_agent_pending_approvals_run_id_agent_runs"),
        ),
        sa.PrimaryKeyConstraint("approval_event_id", name=op.f("pk_agent_pending_approvals")),
    )
    with op.batch_alter_table("agent_pending_approvals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_agent_pending_approvals_room_id"), ["room_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_pending_approvals", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_agent_pending_approvals_room_id"))

    op.drop_table("agent_pending_approvals")
    with op.batch_alter_table("agent_runs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_agent_runs_room_id"))
        batch_op.drop_index("ix_agent_runs_agent_created")

    op.drop_table("agent_runs")
