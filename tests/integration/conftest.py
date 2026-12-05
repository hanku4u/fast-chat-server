from collections.abc import AsyncIterator
from typing import Any

import pytest

from fast_chat_server.testing.harness import FederationNetwork, TestHomeserver
from tests.conftest import POSTGRES_URL, REDIS_URL, reset_postgres

ENG = "eng.corp.example"
SALES = "sales.corp.example"


@pytest.fixture
async def hs(database_url: str) -> AsyncIterator[TestHomeserver]:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)
    if REDIS_URL:
        from redis.asyncio import Redis

        client = Redis.from_url(REDIS_URL)
        await client.flushdb()
        await client.aclose()
    async with TestHomeserver(database_url=database_url, redis_url=REDIS_URL) as server:
        yield server


@pytest.fixture
async def servers(
    tmp_path: Any,
) -> AsyncIterator[tuple[FederationNetwork, TestHomeserver, TestHomeserver]]:
    """eng on SQLite, sales on Postgres when available (else SQLite)."""
    net = FederationNetwork()
    sales_db = f"sqlite+aiosqlite:///{tmp_path}/sales.db"
    if POSTGRES_URL:
        await reset_postgres(POSTGRES_URL)
        sales_db = POSTGRES_URL
    eng = net.homeserver(ENG, database_url=f"sqlite+aiosqlite:///{tmp_path}/eng.db")
    sales = net.homeserver(
        SALES, database_url=sales_db, auth={"gitlab": {"allowed_groups": ["sales", "eng"]}}
    )
    async with eng, sales:
        yield net, eng, sales
