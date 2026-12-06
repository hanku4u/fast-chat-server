"""user connections to company services

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_connections",
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("service_id", sa.String(length=32), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column("token_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("token_hint", sa.String(length=8), nullable=True),
        sa.Column("account_name", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_ts", sa.BigInteger(), nullable=False),
        sa.Column("updated_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"], name=op.f("fk_user_connections_user_id_users")
        ),
        sa.PrimaryKeyConstraint("user_id", "service_id", name=op.f("pk_user_connections")),
    )


def downgrade() -> None:
    op.drop_table("user_connections")
