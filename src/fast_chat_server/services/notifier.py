"""Wakes long-polling ``/sync`` requests when something changes.

Wake-ups are hints: a woken request re-reads the database. Messages go through
the bus, so with Redis every worker's waiters are woken. Waiters compare a
local *generation* counter, never stream positions, so a wake-up can't be
lost to transactions committing out of order.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.bus import Bus

logger = logging.getLogger(__name__)

CHANNEL = "wake"
_SESSION_FLAG = "fcs_wake"


def request_wake(session: AsyncSession) -> None:
    """Mark a write transaction as needing a wake-up once it commits."""
    session.info[_SESSION_FLAG] = True


def wake_requested(session: AsyncSession) -> bool:
    return bool(session.info.get(_SESSION_FLAG))


class StreamNotifier:
    def __init__(self, bus: Bus) -> None:
        self._bus = bus
        self._generation = 0
        self._changed = asyncio.Condition()
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._closing = False
        self._closing_task: asyncio.Task[None] | None = None

    @property
    def generation(self) -> int:
        return self._generation

    async def start(self) -> None:
        self._task = asyncio.create_task(self._listen(), name="fcs-notifier")
        await asyncio.wait_for(self._ready.wait(), timeout=10)

    @property
    def closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        """The server is shutting down: wake every waiter, and make waits return at
        once from now on, so long-polling requests finish instead of being cancelled."""
        if self._closing:
            return
        self._closing = True
        self._closing_task = asyncio.get_running_loop().create_task(self._bump())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _listen(self) -> None:
        while True:
            try:
                async with self._bus.notifier.subscribe(CHANNEL) as sub:
                    self._ready.set()
                    while True:
                        message = await sub.get(timeout=30)
                        if message is not None:
                            await self._bump()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("notifier subscription failed; retrying")
                await self._bump()  # wake everyone so nothing waits on a dead channel
                await asyncio.sleep(1)

    async def _bump(self) -> None:
        async with self._changed:
            self._generation += 1
            self._changed.notify_all()

    async def wake(self) -> None:
        await self._bus.notifier.publish(CHANNEL, "1")

    async def wait(self, generation: int, timeout: float) -> bool:
        """Wait until the generation moves past ``generation``. False on timeout, and
        when the server is shutting down (see ``close``)."""
        if self._closing:
            return False
        async with self._changed:
            try:
                await asyncio.wait_for(
                    self._changed.wait_for(lambda: self._closing or self._generation != generation),
                    timeout,
                )
            except TimeoutError:
                return False
        return not self._closing
