"""Run Alembic migrations programmatically (at startup or via ``fcs migrate``)."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Connection

from fast_chat_server.storage.database import Database

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
# Arbitrary constant so concurrent workers don't migrate at the same time.
_PG_MIGRATION_LOCK_ID = 0x46435331  # "FCS1"


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    return cfg


def _upgrade(connection: Connection, revision: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = connection
    command.upgrade(cfg, revision)


async def upgrade_database(db: Database, revision: str = "head") -> None:
    async with db.engine.begin() as conn:
        if db.is_postgres:
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(:id)"), {"id": _PG_MIGRATION_LOCK_ID}
            )
        await conn.run_sync(_upgrade, revision)


def _downgrade(connection: Connection, revision: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = connection
    command.downgrade(cfg, revision)


async def downgrade_database(db: Database, revision: str) -> None:
    async with db.engine.begin() as conn:
        if db.is_postgres:
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(:id)"), {"id": _PG_MIGRATION_LOCK_ID}
            )
        await conn.run_sync(_downgrade, revision)
