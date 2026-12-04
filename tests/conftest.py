"""Shared fixtures.

Backends are selected by environment variables so CI can run the same suite in
a matrix:

* ``FCS_TEST_DATABASE_URL``: a Postgres URL. Tests using ``db`` run against
  SQLite (a temporary file) *and* this database. The database is wiped before each test.
* ``FCS_TEST_REDIS_URL``: a Redis or Dragonfly URL. Redis-backed bus tests are
  skipped without it. The selected DB index is flushed before each test.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text

from fast_chat_server.storage import Database

POSTGRES_URL = os.environ.get("FCS_TEST_DATABASE_URL")
REDIS_URL = os.environ.get("FCS_TEST_REDIS_URL")

# "sqlite" becomes a fresh file per test (see ``database_url``): in-memory SQLite
# shares one connection between sessions, which background tasks can disturb.
DATABASE_PARAMS = [pytest.param("sqlite", id="sqlite")]
if POSTGRES_URL:
    DATABASE_PARAMS.append(pytest.param(POSTGRES_URL, id="postgres"))


async def reset_postgres(url: str) -> None:
    db = Database(url)
    async with db.engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await db.close()


@pytest.fixture(params=DATABASE_PARAMS)
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path}/fcs.db"
    return str(request.param)


@pytest.fixture
async def db(database_url: str) -> AsyncIterator[Database]:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)
    database = Database(database_url)
    try:
        yield database
    finally:
        await database.close()
