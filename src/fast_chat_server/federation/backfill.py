"""Fetching a room's older history from other servers (``/backfill``).

A server that joins a room over federation receives the room's state, but none of
its timeline. When a client paginates ``/messages`` past the oldest event we
have, we ask another server in the room for the events before it.

Backfilled events get *negative* stream positions, counting down from the
``backfill`` stream. ``/messages`` orders by stream position, so they read as
older than everything already stored. ``/sync`` never returns them, since sync
tokens are never negative.

Each event is checked like any other PDU (signatures, content hash, auth against
its own auth events). It joins the timeline but does not change current state,
forward extremities, or anything sent to other servers: history is read only.
Events we already hold as outliers (the state received when joining) are moved
into the timeline the same way.

Limitations: history stops at the first gap that can't be filled; gaps in the
middle of the timeline (after a partition healed through ``/state_ids``) are not
filled; and the state *before* a backfilled event isn't computed, so it is
authorised against its auth events only.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from fast_chat_server.core.auth_rules import AuthError, check_auth_rules
from fast_chat_server.core.canonical_json import encode_canonical_json
from fast_chat_server.core.ids import UserID
from fast_chat_server.core.room_versions import RoomVersion, get_room_version
from fast_chat_server.core.signing import SignatureError
from fast_chat_server.federation.client import FederationError, q
from fast_chat_server.federation.inbound import PduError
from fast_chat_server.observability import event_type_label
from fast_chat_server.services.events import load_event_json, pdu_without_id
from fast_chat_server.storage.models import (
    CurrentStateEvent,
    Event,
    EventAuth,
    EventEdge,
    Room,
    RoomMembership,
)
from fast_chat_server.storage.streams import allocate_stream_positions

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

BACKFILL_STREAM = "backfill"
MAX_FRONTIER = 5
MAX_LIMIT = 100
# After a backfill that found nothing new, don't ask again for a while.
RETRY_EMPTY_SECONDS = 60.0


def _state_map(events: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(e["type"], e["state_key"]): e for e in events if "state_key" in e}


class BackfillHandler:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._empty_until: dict[str, float] = {}

    @property
    def _inbound(self) -> Any:
        return self.server.federation.inbound

    # --- where history stops ---------------------------------------------------------

    async def frontier(self, session: AsyncSession, room_id: str) -> list[str]:
        """The oldest timeline events whose ``prev_events`` aren't in the timeline.

        Empty once the room's create event is in the timeline (the start of the
        room): gaps in the middle are not backfilled.
        """
        create = (
            await session.execute(
                select(Event.outlier).where(
                    Event.room_id == room_id, Event.type == "m.room.create", Event.state_key == ""
                )
            )
        ).scalar_one_or_none()
        if create is False:
            return []
        timeline = select(Event.event_id).where(Event.room_id == room_id, Event.outlier.is_(False))
        rows = await session.execute(
            select(Event.event_id, Event.depth)
            .join(EventEdge, EventEdge.event_id == Event.event_id)
            .where(
                Event.room_id == room_id,
                Event.outlier.is_(False),
                EventEdge.prev_event_id.not_in(timeline),
            )
            .distinct()
            .order_by(Event.depth, Event.event_id)
            .limit(MAX_FRONTIER)
        )
        return [event_id for event_id, _depth in rows]

    async def has_more(self, session: AsyncSession, room_id: str) -> bool:
        if time.monotonic() < self._empty_until.get(room_id, 0.0):
            return False
        return bool(await self.frontier(session, room_id))

    # --- fetching -----------------------------------------------------------------------

    async def _servers(self, session: AsyncSession, room_id: str) -> list[str]:
        rows = await session.execute(
            select(CurrentStateEvent.state_key).where(
                CurrentStateEvent.room_id == room_id,
                CurrentStateEvent.type == "m.room.member",
                CurrentStateEvent.membership == "join",
            )
        )
        local = self.server.settings.server_name
        servers = sorted({UserID.parse(u).server_name for u in rows.scalars()} - {local})
        # The room's creator usually has the most history.
        creator = room_id.split(":", 1)[-1]
        if creator in servers:
            servers.remove(creator)
            servers.insert(0, creator)
        return [s for s in servers if self.server.settings.federation.allows(s)]

    async def backfill(self, room_id: str, limit: int) -> int:
        """Fetch up to ``limit`` older events into the timeline; returns how many."""
        if not self.server.federation.enabled:
            return 0
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
            if room is None:
                return 0
            version = get_room_version(room.room_version)
            frontier = await self.frontier(session, room_id)
            servers = await self._servers(session, room_id)
        if not frontier or not servers:
            return 0
        limit = max(1, min(limit, MAX_LIMIT))
        for origin in servers:
            try:
                body = await self.server.federation.client.get_json(
                    origin,
                    f"/_matrix/federation/v1/backfill/{q(room_id)}",
                    query={"v": frontier, "limit": str(limit + len(frontier))},
                )
            except FederationError as exc:
                logger.info("backfill of %s from %s failed: %s", room_id, origin, exc)
                continue
            pdus = body.get("pdus")
            if not isinstance(pdus, list):
                continue
            added = await self._store(origin, room, version, pdus)
            if added:
                self._empty_until.pop(room_id, None)
                return added
        self._empty_until[room_id] = time.monotonic() + RETRY_EMPTY_SECONDS
        return 0

    async def _verify(
        self, room_id: str, version: RoomVersion, pdus: list[Any]
    ) -> dict[str, dict[str, Any]]:
        events: dict[str, dict[str, Any]] = {}
        for pdu in pdus:
            try:
                event = await self._inbound.verified(pdu, version)
            except (PduError, SignatureError, FederationError) as exc:
                logger.info("dropping backfilled PDU: %s", exc)
                continue
            if event["room_id"] == room_id:
                events[event["event_id"]] = event
        return events

    async def _store(self, origin: str, room: Room, version: RoomVersion, pdus: list[Any]) -> int:
        room_id = room.room_id
        events = await self._verify(room_id, version, pdus)
        async with self.server.db.read() as session:
            known = {
                r.event_id: r.outlier
                for r in (
                    await session.execute(
                        select(Event.event_id, Event.outlier).where(Event.event_id.in_(events))
                    )
                )
            }
        # Already in the timeline: nothing to do.
        events = {i: e for i, e in events.items() if known.get(i) is not False}
        if not events:
            return 0
        # Auth events we don't have: fetch them, stored as outliers.
        wanted = {a for e in events.values() for a in e["auth_events"]} - set(events)
        missing = wanted - await self._inbound._known(wanted)
        fetched = []
        for auth_id in missing:
            try:
                fetched.append(await self._inbound.fetch_event(origin, auth_id, version))
            except (FederationError, PduError, SignatureError) as exc:
                logger.info("backfill: missing auth event %s: %s", auth_id, exc)
        if fetched:
            await self._inbound.store_outliers(room, fetched, origin)

        # Oldest first, so auth events in the batch are stored before their users.
        ordered = sorted(
            events.values(),
            key=lambda e: (
                int(e.get("depth", 0)),
                int(e.get("origin_server_ts", 0)),
                e["event_id"],
            ),
        )
        async with self._inbound._room_locks[room_id], self.server.transaction() as session:
            top = await allocate_stream_positions(session, BACKFILL_STREAM, len(ordered))
            # The oldest event gets the lowest position.
            positions = {e["event_id"]: -(top - i) for i, e in enumerate(ordered)}
            for event in ordered:
                await self._store_one(session, event, version, positions[event["event_id"]])
            await self._apply_redactions(session, room_id, version, set(positions))
        return len(ordered)

    async def _store_one(
        self, session: AsyncSession, event: dict[str, Any], version: RoomVersion, position: int
    ) -> None:
        event_id = event["event_id"]
        existing = await session.get(Event, event_id)
        if existing is not None:
            if existing.outlier:
                # An outlier (e.g. state received when joining) joins the timeline.
                existing.outlier = False
                existing.stream_ordering = position
            return
        auth_rows = await self.server.events.get_events(session, event["auth_events"])
        auth = _state_map(
            load_event_json(r.json, i) for i, r in auth_rows.items() if not r.rejected_reason
        )
        reason = None
        try:
            if len(auth_rows) != len(set(event["auth_events"])):
                raise AuthError("missing auth events")
            check_auth_rules(event, auth, version)
        except AuthError as exc:
            reason = str(exc)
        state_key = event.get("state_key")
        session.add(
            Event(
                event_id=event_id,
                room_id=event["room_id"],
                type=event["type"],
                state_key=state_key,
                sender=event["sender"],
                origin_server_ts=int(event.get("origin_server_ts", 0)),
                depth=int(event.get("depth", 0)),
                stream_ordering=position,
                json=encode_canonical_json(
                    pdu_without_id(event), strict=version.strict_canonicaljson
                ).decode("utf-8"),
                outlier=False,
                rejected_reason=reason,
                soft_failed=False,
                state_group=None,
            )
        )
        await session.flush()
        if reason is None:  # newly stored and accepted
            self.server.metrics.events.labels(
                "backfill", event_type_label(event["type"], "state_key" in event)
            ).inc()
        for prev in event.get("prev_events", []):
            session.add(EventEdge(event_id=event_id, prev_event_id=prev))
        for auth_id in event.get("auth_events", []):
            session.add(EventAuth(event_id=event_id, auth_event_id=auth_id))
        if event["type"] == "m.room.member" and state_key is not None and not reason:
            session.add(
                RoomMembership(
                    event_id=event_id,
                    user_id=state_key,
                    room_id=event["room_id"],
                    sender=event["sender"],
                    membership=str(event["content"].get("membership")),
                )
            )
        await session.flush()

    async def _apply_redactions(
        self, session: AsyncSession, room_id: str, version: RoomVersion, new_ids: set[str]
    ) -> None:
        """Redactions in the batch, and stored redactions whose target just arrived."""
        rows = (
            await session.execute(
                select(Event).where(
                    Event.room_id == room_id,
                    Event.type == "m.room.redaction",
                    Event.rejected_reason.is_(None),
                )
            )
        ).scalars()
        for row in rows:
            redaction = load_event_json(row.json, row.event_id)
            target = (
                redaction["content"].get("redacts")
                if version.redacts_in_content
                else redaction.get("redacts")
            )
            if row.event_id not in new_ids and target not in new_ids:
                continue
            auth_rows = await self.server.events.get_events(session, redaction["auth_events"])
            state = _state_map(load_event_json(r.json, i) for i, r in auth_rows.items())
            await self.server.events._apply_redaction(
                session, redaction, row.event_id, version, state
            )
