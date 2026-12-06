from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.client import PubSub


class RedisSubscription:
    def __init__(self, pubsub: PubSub) -> None:
        self._pubsub = pubsub

    async def get(self, timeout: float | None = None) -> str | None:
        message: dict[str, Any] | None = await self._pubsub.get_message(
            ignore_subscribe_messages=True, timeout=timeout
        )
        if message is None:
            return None
        data = message["data"]
        return data.decode() if isinstance(data, bytes) else str(data)


class RedisNotifier:
    def __init__(self, client: Redis, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    async def publish(self, channel: str, message: str) -> None:
        await self._client.publish(self._prefix + channel, message)

    @asynccontextmanager
    async def subscribe(self, channel: str) -> AsyncIterator[RedisSubscription]:
        pubsub = self._client.pubsub()
        name = self._prefix + channel
        try:
            await pubsub.subscribe(name)
            # Wait for the server's confirmation so no publish after this point is missed.
            while True:
                msg = await pubsub.get_message(timeout=5.0)
                if msg is None:
                    raise TimeoutError(f"no subscribe confirmation for {name}")
                if msg["type"] == "subscribe":
                    break
            yield RedisSubscription(pubsub)
        finally:
            await pubsub.unsubscribe(name)
            await pubsub.aclose()


class RedisCache:
    def __init__(self, client: Redis, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    async def get(self, key: str) -> bytes | None:
        value: bytes | str | None = await self._client.get(self._prefix + key)
        if value is None:
            return None
        return value.encode() if isinstance(value, str) else value

    async def set(self, key: str, value: bytes, ttl_ms: int | None = None) -> None:
        await self._client.set(self._prefix + key, value, px=ttl_ms)

    async def delete(self, key: str) -> None:
        await self._client.delete(self._prefix + key)

    async def add(self, key: str, value: bytes, ttl_ms: int) -> bool:
        return bool(await self._client.set(self._prefix + key, value, px=ttl_ms, nx=True))

    async def pop(self, key: str) -> bytes | None:
        value: bytes | str | None = await self._client.getdel(self._prefix + key)
        if value is None:
            return None
        return value.encode() if isinstance(value, str) else value
