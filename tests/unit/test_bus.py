import asyncio
from collections.abc import AsyncIterator

import pytest

from fast_chat_server.bus import Bus, create_bus
from tests.conftest import REDIS_URL

BUS_PARAMS = [pytest.param(None, id="memory")]
if REDIS_URL:
    BUS_PARAMS.append(pytest.param(REDIS_URL, id="redis"))


@pytest.fixture(params=BUS_PARAMS)
async def bus(request: pytest.FixtureRequest) -> AsyncIterator[Bus]:
    url = request.param
    if url:
        from redis.asyncio import Redis

        client = Redis.from_url(url)
        await client.flushdb()
        await client.aclose()
    b = create_bus(url, namespace="test.example")
    yield b
    await b.close()


async def test_publish_subscribe(bus: Bus) -> None:
    async with bus.notifier.subscribe("room:!a") as sub:
        await bus.notifier.publish("room:!a", "hello")
        await bus.notifier.publish("room:!other", "not for us")
        assert await sub.get(timeout=2) == "hello"
        assert await sub.get(timeout=0.05) is None


async def test_multiple_subscribers(bus: Bus) -> None:
    async with bus.notifier.subscribe("c") as s1, bus.notifier.subscribe("c") as s2:
        await bus.notifier.publish("c", "x")
        assert await asyncio.gather(s1.get(2), s2.get(2)) == ["x", "x"]


async def test_publish_without_subscribers(bus: Bus) -> None:
    await bus.notifier.publish("nobody", "x")


async def test_cache(bus: Bus) -> None:
    assert await bus.cache.get("k") is None
    await bus.cache.set("k", b"v")
    assert await bus.cache.get("k") == b"v"
    await bus.cache.delete("k")
    assert await bus.cache.get("k") is None
    await bus.cache.set("short", b"v", ttl_ms=50)
    await asyncio.sleep(0.12)
    assert await bus.cache.get("short") is None


async def test_namespaces_are_isolated(bus: Bus) -> None:
    other = create_bus(REDIS_URL if bus.backend == "redis" else None, namespace="other.example")
    try:
        await bus.cache.set("k", b"mine")
        assert await other.cache.get("k") is None
    finally:
        await other.close()


async def test_cache_pop_is_atomic(bus: Bus) -> None:
    """#8: one-time values (login tokens, SSO state) can be taken only once."""
    assert await bus.cache.pop("missing") is None
    await bus.cache.set("once", b"v")
    results = await asyncio.gather(*(bus.cache.pop("once") for _ in range(10)))
    assert results.count(b"v") == 1
    assert results.count(None) == 9
    assert await bus.cache.get("once") is None
    await bus.cache.set("expired", b"v", ttl_ms=1)
    await asyncio.sleep(0.02)
    assert await bus.cache.pop("expired") is None


async def test_cache_add_is_atomic(bus: Bus) -> None:
    """Leases: only one of many callers gets the key, until it expires."""
    results = await asyncio.gather(*(bus.cache.add("lease", b"x", 100) for _ in range(10)))
    assert results.count(True) == 1
    assert await bus.cache.get("lease") == b"x"
    await asyncio.sleep(0.15)
    assert await bus.cache.add("lease", b"y", 100) is True
    assert await bus.cache.get("lease") == b"y"
    await bus.cache.set("kept", b"v")
    assert await bus.cache.add("kept", b"other", 100) is False
    assert await bus.cache.get("kept") == b"v"
