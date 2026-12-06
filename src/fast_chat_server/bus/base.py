from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol


class Subscription(Protocol):
    async def get(self, timeout: float | None = None) -> str | None:
        """Next message, or ``None`` if ``timeout`` seconds pass first."""


class Notifier(Protocol):
    async def publish(self, channel: str, message: str) -> None: ...

    def subscribe(self, channel: str) -> AbstractAsyncContextManager[Subscription]:
        """Subscribe; messages published after entering the context are delivered."""


class Cache(Protocol):
    async def get(self, key: str) -> bytes | None: ...

    async def set(self, key: str, value: bytes, ttl_ms: int | None = None) -> None: ...

    async def delete(self, key: str) -> None: ...

    async def pop(self, key: str) -> bytes | None:
        """Get and delete in one atomic step: for values that may be used once."""
        ...

    async def add(self, key: str, value: bytes, ttl_ms: int) -> bool:
        """Set ``key`` only if it has no value, atomically; True if it was set.

        For "only one worker does this for a while" (a lease that expires)."""
        ...


@dataclass
class Bus:
    notifier: Notifier
    cache: Cache
    backend: str
    _closers: tuple[object, ...] = ()

    async def close(self) -> None:
        for closer in self._closers:
            aclose = getattr(closer, "aclose", None)
            if aclose is not None:
                await aclose()
