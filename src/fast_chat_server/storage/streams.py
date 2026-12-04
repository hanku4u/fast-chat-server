"""Allocation of stream positions.

``UPDATE ... RETURNING`` on a per-stream row works the same on SQLite (3.35+) and
Postgres. On Postgres the row lock is held until the allocating transaction
commits, so positions become visible in order. That serialises writers of one
stream, which is fine at departmental scale and avoids the "gap" bookkeeping a
sequence-based allocator would need for /sync correctness.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.storage.models import StreamPosition


async def allocate_stream_positions(session: AsyncSession, stream: str, count: int = 1) -> int:
    """Reserve ``count`` positions and return the highest. Call inside a write transaction."""
    if count < 1:
        raise ValueError("count must be >= 1")
    dialect = session.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    await session.execute(
        insert(StreamPosition)
        .values(stream_name=stream, position=0)
        .on_conflict_do_nothing(index_elements=["stream_name"])
    )
    result = await session.execute(
        update(StreamPosition)
        .where(StreamPosition.stream_name == stream)
        .values(position=StreamPosition.position + count)
        .returning(StreamPosition.position)
    )
    return int(result.scalar_one())


async def current_stream_position(session: AsyncSession, stream: str) -> int:
    result = await session.execute(
        select(StreamPosition.position).where(StreamPosition.stream_name == stream)
    )
    return int(result.scalar_one_or_none() or 0)
