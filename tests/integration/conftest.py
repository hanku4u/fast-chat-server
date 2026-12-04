from collections.abc import AsyncIterator

import pytest

from fast_chat_server.testing.harness import TestHomeserver
from tests.conftest import REDIS_URL, reset_postgres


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
