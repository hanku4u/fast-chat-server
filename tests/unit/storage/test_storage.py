import asyncio
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection

from fast_chat_server.storage import Database
from fast_chat_server.storage.migrate import downgrade_database, upgrade_database
from fast_chat_server.storage.models import Base, User
from fast_chat_server.storage.streams import allocate_stream_positions, current_stream_position


def _diff(conn: Connection) -> list[object]:
    ctx = MigrationContext.configure(conn, opts={"compare_type": True})
    return list(compare_metadata(ctx, Base.metadata))


def _tables(conn: Connection) -> set[str]:
    return set(inspect(conn).get_table_names())


async def test_migrations_match_models(db: Database) -> None:
    await upgrade_database(db)
    async with db.engine.connect() as conn:
        assert await conn.run_sync(_diff) == []
        assert {"users", "events", "alembic_version"} <= await conn.run_sync(_tables)


async def test_migrate_is_idempotent_and_reversible(db: Database) -> None:
    await upgrade_database(db)
    await upgrade_database(db)
    await downgrade_database(db, "base")
    async with db.engine.connect() as conn:
        assert await conn.run_sync(_tables) <= {"alembic_version"}
    await upgrade_database(db)


async def test_write_commits_and_rolls_back(db: Database) -> None:
    await upgrade_database(db)
    async with db.write() as session:
        session.add(User(user_id="@a:example.org", created_ts=1))
    with pytest.raises(RuntimeError):
        async with db.write() as session:
            session.add(User(user_id="@b:example.org", created_ts=1))
            await session.flush()
            raise RuntimeError("boom")
    async with db.read() as session:
        ids = (await session.execute(select(User.user_id))).scalars().all()
    assert ids == ["@a:example.org"]


async def test_stream_allocation_is_sequential(db: Database) -> None:
    await upgrade_database(db)
    async with db.write() as session:
        assert await allocate_stream_positions(session, "events") == 1
        assert await allocate_stream_positions(session, "events", 5) == 6
        assert await allocate_stream_positions(session, "receipts") == 1
    async with db.read() as session:
        assert await current_stream_position(session, "events") == 6
        assert await current_stream_position(session, "unknown") == 0


async def test_stream_allocation_concurrent_writers(db: Database) -> None:
    await upgrade_database(db)

    async def allocate() -> int:
        async with db.write() as session:
            return await allocate_stream_positions(session, "events")

    results = await asyncio.gather(*(allocate() for _ in range(25)))
    assert sorted(results) == list(range(1, 26))


async def test_sqlite_file_uses_wal(tmp_path: Path) -> None:
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'fcs.db'}")
    try:
        async with db.read() as session:
            mode = (await session.execute(text("PRAGMA journal_mode"))).scalar_one()
            fks = (await session.execute(text("PRAGMA foreign_keys"))).scalar_one()
        assert (mode, fks) == ("wal", 1)
    finally:
        await db.close()


def test_rejects_unknown_backend() -> None:
    with pytest.raises(ValueError):
        Database("mysql+aiomysql://localhost/x")
