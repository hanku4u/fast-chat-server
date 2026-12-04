"""Alembic environment.

At runtime the server passes an open connection via ``config.attributes["connection"]``
(see ``fast_chat_server.storage.migrate``). For development (``alembic revision
--autogenerate``) it connects using ``FCS_DATABASE_URL``.
"""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from fast_chat_server.storage.models import Base

config = context.config
target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_with_new_engine() -> None:
    url = os.environ.get("FCS_DATABASE_URL", "sqlite+aiosqlite:///./fcs-dev.db")
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(_run)
    await engine.dispose()


connection = config.attributes.get("connection")
if connection is not None:
    _run(connection)
elif context.is_offline_mode():
    raise SystemExit("offline migrations are not supported")
else:
    asyncio.run(_run_with_new_engine())
