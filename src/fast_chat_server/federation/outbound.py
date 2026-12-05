"""Delivering local events and EDUs to other servers.

Progress is durable: ``federation_destinations.last_stream`` records the local
stream position each server has received. After a restart, or when a server
comes back, its worker sends every local event it missed (in rooms the server
takes part in), in order, in transactions of up to 50 PDUs. Typing and
receipt EDUs are kept in memory only: receipts are retried with the next
transaction after a failure, typing notifications are dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select

from fast_chat_server.core.ids import UserID
from fast_chat_server.federation.client import FederationError, q
from fast_chat_server.services.events import MAIN_STREAM, load_event_json, pdu_without_id
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import (
    CurrentStateEvent,
    Event,
    FederationDestination,
    RoomMembership,
)
from fast_chat_server.storage.streams import current_stream_position

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

MAX_PDUS = 50
MAX_EDUS = 100


def server_of(user_id: str) -> str:
    return UserID.parse(user_id).server_name


class OutboundSender:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._wakeups: dict[str, asyncio.Event] = {}
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._edus: defaultdict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=500))
        self._txn_counter = int(time.time() * 1000)
        self._running = False
        self._tasks: set[asyncio.Task[None]] = set()
        self._backing_off: set[str] = set()
        self._pokes: dict[str, asyncio.Event] = {}

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @property
    def local(self) -> str:
        return self.server.settings.server_name

    async def start(self) -> None:
        self._running = True
        async with self.server.db.read() as session:
            rows = await session.execute(select(FederationDestination.destination))
            for destination in rows.scalars():
                self._ensure_worker(destination)

    async def stop(self) -> None:
        self._running = False
        for task in [*self._workers.values(), *self._tasks]:
            task.cancel()
        await asyncio.gather(*self._workers.values(), *self._tasks, return_exceptions=True)
        self._workers.clear()

    async def wait_idle(self, timeout: float = 10.0) -> None:
        """Tests: wait until every destination has caught up or is backing off."""
        deadline = time.monotonic() + timeout
        busy: list[str] = []
        while time.monotonic() < deadline:
            # Finished tasks leave ``_tasks`` in a done-callback: always yield to the
            # loop, or awaiting already-done tasks would spin without ever running it.
            pending = [t for t in self._tasks if not t.done()]
            if pending:
                await asyncio.wait(pending, timeout=max(deadline - time.monotonic(), 0))
                continue
            busy = [d for d, e in self._wakeups.items() if e.is_set()]
            busy += [d for d in self._edus if self._edus[d]]
            busy = [d for d in busy if d not in self._backing_off]  # unreachable: not "busy"
            if not busy:
                return
            await asyncio.sleep(0.01)
        detail = self._describe(busy) if busy else f"{len(self._tasks)} routing tasks pending"
        raise TimeoutError(f"{self.local}: federation sender still busy: {detail}")

    def _describe(self, destinations: list[str]) -> str:
        parts = []
        for d in destinations:
            task = self._workers.get(d)
            if task is None:
                worker = "no worker"
            elif not task.done():
                worker = "running"
            elif task.cancelled():
                worker = "cancelled"
            else:
                worker = f"died: {task.exception()!r}"
            parts.append(f"{d} ({worker}, {len(self._edus[d])} EDUs queued)")
        return ", ".join(parts)

    def is_backing_off(self, destination: str) -> bool:
        return destination in self._backing_off

    def retry_now(self, destination: str, *, force: bool = False) -> None:
        """Stop backing off from ``destination`` (it just contacted us, so it's up).

        ``force`` also wakes a destination that isn't backing off (admin retry).
        """
        if destination not in self._backing_off and not force:
            return
        self._backing_off.discard(destination)
        self._pokes.setdefault(destination, asyncio.Event()).set()
        self._ensure_worker(destination)

    # --- destinations ------------------------------------------------------------------

    async def servers_in_room(self, session: Any, room_id: str) -> set[str]:
        rows = await session.execute(
            select(CurrentStateEvent.state_key).where(
                CurrentStateEvent.room_id == room_id,
                CurrentStateEvent.type == "m.room.member",
                CurrentStateEvent.membership == "join",
            )
        )
        return {server_of(u) for u in rows.scalars()} - {self.local}

    def _ensure_worker(self, destination: str) -> None:
        if not self._running or not self.server.settings.federation.allows(destination):
            return
        wake = self._wakeups.setdefault(destination, asyncio.Event())
        wake.set()
        task = self._workers.get(destination)
        if task is None or task.done():
            self._workers[destination] = asyncio.create_task(self._worker(destination))

    def on_event(self, event: dict[str, Any]) -> None:
        """Event listener: a local event was persisted."""
        if not self._running or server_of(event["sender"]) != self.local:
            return
        self._spawn(self._route(event))

    async def _route(self, event: dict[str, Any]) -> None:
        try:
            async with self.server.db.read() as session:
                destinations = await self.servers_in_room(session, event["room_id"])
                row = await session.get(Event, event["event_id"])
                position = row.stream_ordering if row else 0
            if event["type"] == "m.room.member" and event.get("state_key"):
                # The target learns about kicks and bans even though it has left.
                destinations.add(server_of(event["state_key"]))
            destinations.discard(self.local)
            for destination in destinations:
                await self._register(destination, position - 1)
                self._ensure_worker(destination)
        except Exception:
            logger.exception("routing %s failed", event.get("event_id"))

    async def _register(self, destination: str, start_after: int) -> None:
        async with self.server.db.read() as session:
            exists = await session.get(FederationDestination, destination)
        if exists is None:
            async with self.server.transaction() as session:
                if await session.get(FederationDestination, destination) is None:
                    session.add(
                        FederationDestination(
                            destination=destination,
                            last_stream=start_after,
                            failures=0,
                            retry_after_ts=0,
                        )
                    )

    def send_edu(self, room_id: str, edu_type: str, content: dict[str, Any]) -> None:
        if not self._running:
            return
        self._spawn(self._queue_edu(room_id, {"edu_type": edu_type, "content": content}))

    async def _queue_edu(self, room_id: str, edu: dict[str, Any]) -> None:
        async with self.server.db.read() as session:
            destinations = await self.servers_in_room(session, room_id)
        for destination in destinations:
            self._edus[destination].append(edu)
            self._ensure_worker(destination)

    # --- delivery ----------------------------------------------------------------------

    async def _pending_pdus(self, destination: str, after: int) -> tuple[list[dict[str, Any]], int]:
        """Local events after ``after`` in rooms ``destination`` takes part in."""
        suffix = f":{destination}"
        async with self.server.db.read() as session:
            rooms = select(CurrentStateEvent.room_id).where(
                CurrentStateEvent.type == "m.room.member",
                CurrentStateEvent.membership == "join",
                CurrentStateEvent.state_key.endswith(suffix),
            )
            targeted = select(RoomMembership.event_id).where(
                RoomMembership.user_id.endswith(suffix)
            )
            # Read the position first. Positions become visible in order (see
            # storage/streams.py), so every event at or below it is committed and
            # will be in the query below; reading it afterwards could count an event
            # committed in between as sent (Postgres READ COMMITTED).
            position = await current_stream_position(session, MAIN_STREAM)
            rows = (
                (
                    await session.execute(
                        select(Event)
                        .where(
                            Event.stream_ordering > after,
                            Event.sender.endswith(f":{self.local}"),
                            Event.outlier.is_(False),
                            Event.rejected_reason.is_(None),
                            or_(Event.room_id.in_(rooms), Event.event_id.in_(targeted)),
                        )
                        .order_by(Event.stream_ordering)
                        .limit(MAX_PDUS)
                    )
                )
                .scalars()
                .all()
            )
            if len(rows) < MAX_PDUS:
                last = max([position, *(r.stream_ordering for r in rows)])
            else:
                last = rows[-1].stream_ordering
        pdus = [pdu_without_id(load_event_json(r.json, r.event_id)) for r in rows]
        return pdus, last

    async def _worker(self, destination: str) -> None:
        wake = self._wakeups[destination]
        settings = self.server.settings.federation
        while self._running:
            await wake.wait()
            async with self.server.db.read() as session:
                state = await session.get(FederationDestination, destination)
            if state is None:
                # A destination we have sent nothing to (the first thing queued for
                # it was an EDU): start from now, not from the beginning of history.
                async with self.server.db.read() as session:
                    position = await current_stream_position(session, MAIN_STREAM)
                await self._register(destination, position)
                continue
            delay = (state.retry_after_ts - now_ms()) / 1000
            poke = self._pokes.setdefault(destination, asyncio.Event())
            if delay > 0 and not poke.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(poke.wait(), delay)
            poke.clear()
            pdus, last = await self._pending_pdus(destination, state.last_stream)
            edus: list[dict[str, Any]] = []
            while self._edus[destination] and len(edus) < MAX_EDUS:
                edus.append(self._edus[destination].popleft())
            if not pdus and not edus:
                if last > state.last_stream:
                    await self._record(destination, last=last)
                wake.clear()
                continue
            self._txn_counter += 1
            try:
                await self.server.federation.client.put_json(
                    destination,
                    f"/_matrix/federation/v1/send/{q(str(self._txn_counter))}",
                    {
                        "origin": self.local,
                        "origin_server_ts": now_ms(),
                        "pdus": pdus,
                        "edus": edus,
                    },
                )
            except FederationError as exc:
                # Put the EDUs back for the next attempt, except typing notifications,
                # which will be stale by then.
                self._edus[destination].extendleft(
                    reversed([e for e in edus if e.get("edu_type") != "m.typing"])
                )
                failures = state.failures + 1
                backoff = min(
                    settings.retry_initial_seconds * 2 ** (failures - 1), settings.retry_max_seconds
                )
                logger.warning(
                    "sending to %s failed (%s); retry in %.1fs", destination, exc, backoff
                )
                self._backing_off.add(destination)
                self.server.metrics.federation_backing_off.labels(destination).set(1)
                await self._record(
                    destination, failures=failures, retry_after=now_ms() + int(backoff * 1000)
                )
                continue
            self._backing_off.discard(destination)
            metrics = self.server.metrics
            metrics.federation_backing_off.labels(destination).set(0)
            metrics.federation_pdus_sent.labels(destination).inc(len(pdus))
            metrics.federation_edus_sent.labels(destination).inc(len(edus))
            await self._record(destination, last=last, failures=0, retry_after=0)

    async def _record(
        self,
        destination: str,
        *,
        last: int | None = None,
        failures: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        async with self.server.transaction() as session:
            row = await session.get(FederationDestination, destination)
            if row is None:
                return
            if last is not None:
                row.last_stream = max(row.last_stream, last)
            if failures is not None:
                row.failures = failures
            if retry_after is not None:
                row.retry_after_ts = retry_after
