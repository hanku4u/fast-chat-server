from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class MemorySubscription:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[str] = asyncio.Queue()

    async def get(self, timeout: float | None = None) -> str | None:
        try:
            return await asyncio.wait_for(self.queue.get(), timeout)
        except TimeoutError:
            return None


class MemoryNotifier:
    def __init__(self) -> None:
        self._subscribers: defaultdict[str, set[MemorySubscription]] = defaultdict(set)

    async def publish(self, channel: str, message: str) -> None:
        for subscription in list(self._subscribers.get(channel, ())):
            subscription.queue.put_nowait(message)

    @asynccontextmanager
    async def subscribe(self, channel: str) -> AsyncIterator[MemorySubscription]:
        subscription = MemorySubscription()
        self._subscribers[channel].add(subscription)
        try:
            yield subscription
        finally:
            self._subscribers[channel].discard(subscription)
            if not self._subscribers[channel]:
                del self._subscribers[channel]


class MemoryCache:
    def __init__(self, max_entries: int = 10_000) -> None:
        self._data: dict[str, tuple[bytes, float | None]] = {}
        self._max_entries = max_entries

    async def get(self, key: str) -> bytes | None:
        item = self._data.get(key)
        if item is None:
            return None
        value, expires = item
        if expires is not None and expires <= time.monotonic():
            del self._data[key]
            return None
        return value

    async def set(self, key: str, value: bytes, ttl_ms: int | None = None) -> None:
        if len(self._data) >= self._max_entries and key not in self._data:
            # Evict the oldest insertion; good enough for a bounded local cache.
            self._data.pop(next(iter(self._data)))
        expires = time.monotonic() + ttl_ms / 1000 if ttl_ms is not None else None
        self._data[key] = (value, expires)

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)

    async def add(self, key: str, value: bytes, ttl_ms: int) -> bool:
        # No await between the check and the set, so this is atomic.
        item = self._data.get(key)
        if item is not None and (item[1] is None or item[1] > time.monotonic()):
            return False
        self._data.pop(key, None)
        await self.set(key, value, ttl_ms)
        return True

    async def pop(self, key: str) -> bytes | None:
        # No await between the lookup and the removal, so this is atomic.
        item = self._data.pop(key, None)
        if item is None:
            return None
        value, expires = item
        if expires is not None and expires <= time.monotonic():
            return None
        return value
