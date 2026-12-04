"""Room state at events: state groups (load/store) and state resolution against the DB."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.core.room_versions import RoomVersion
from fast_chat_server.core.state_res import StateIds, StateKey, resolve_state
from fast_chat_server.storage.models import CurrentStateEvent, Event, EventAuth, Room, StateGroup

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

SNAPSHOT_INTERVAL = 50
CACHE_SIZE = 1024
# Groups written in this session: not cached until we know the transaction committed.
_NEW_GROUPS_KEY = "fcs_new_state_groups"


def state_after(event: Mapping[str, Any], before: StateIds) -> StateIds:
    after = dict(before)
    if "state_key" in event:
        after[(event["type"], event["state_key"])] = event["event_id"]
    return after


class StateStore:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._cache: OrderedDict[int, StateIds] = OrderedDict()

    # --- state groups ------------------------------------------------------------------

    async def load(self, session: AsyncSession, group_id: int) -> StateIds:
        cached = self._cache.get(group_id)
        if cached is not None:
            self._cache.move_to_end(group_id)
            return dict(cached)
        chain: list[StateGroup] = []
        current: int | None = group_id
        base: StateIds = {}
        while current is not None:
            if current in self._cache and current != group_id:
                base = dict(self._cache[current])
                break
            row = await session.get(StateGroup, current)
            if row is None:
                raise LookupError(f"state group {current} not found")
            chain.append(row)
            current = row.prev_group
        state = base
        for row in reversed(chain):
            for event_type, state_key, event_id in json.loads(row.delta):
                if event_id is None:
                    state.pop((event_type, state_key), None)
                else:
                    state[(event_type, state_key)] = event_id
        if group_id not in session.info.get(_NEW_GROUPS_KEY, set()):
            self._cache[group_id] = dict(state)
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return state

    async def store(
        self,
        session: AsyncSession,
        room_id: str,
        state: Mapping[StateKey, str],
        *,
        prev_group: int | None = None,
    ) -> int:
        """Save a state map, as a delta against ``prev_group`` when given. Returns
        ``prev_group`` itself if nothing changed."""
        chain_length = 0
        rows: list[list[Any]]
        if prev_group is not None:
            prev_row = await session.get(StateGroup, prev_group)
            prev_state = await self.load(session, prev_group)
            if prev_state == dict(state):
                return prev_group
            if prev_row is not None and prev_row.chain_length + 1 < SNAPSHOT_INTERVAL:
                chain_length = prev_row.chain_length + 1
                rows = [[t, k, v] for (t, k), v in state.items() if prev_state.get((t, k)) != v]
                rows += [[t, k, None] for (t, k) in prev_state if (t, k) not in state]
            else:
                prev_group = None
        if prev_group is None:
            rows = [[t, k, v] for (t, k), v in state.items()]
        group = StateGroup(
            room_id=room_id,
            prev_group=prev_group,
            chain_length=chain_length,
            delta=json.dumps(sorted(rows, key=lambda r: (r[0], r[1]))),
        )
        session.add(group)
        await session.flush()
        session.info.setdefault(_NEW_GROUPS_KEY, set()).add(group.id)
        return group.id

    async def current_group(self, session: AsyncSession, room: Room) -> int:
        """The room's current state group, creating it from current state if needed."""
        if room.current_state_group is None:
            rows = await session.execute(
                select(
                    CurrentStateEvent.type, CurrentStateEvent.state_key, CurrentStateEvent.event_id
                ).where(CurrentStateEvent.room_id == room.room_id)
            )
            room.current_state_group = await self.store(
                session, room.room_id, {(t, k): e for t, k, e in rows.all()}
            )
        return room.current_state_group

    async def before(self, session: AsyncSession, event_id: str) -> StateIds | None:
        """State before an event, or None if unknown (outliers, very old events)."""
        group = (
            await session.execute(select(Event.state_group).where(Event.event_id == event_id))
        ).scalar_one_or_none()
        return None if group is None else await self.load(session, group)

    async def after(self, session: AsyncSession, event_id: str) -> StateIds | None:
        row = await session.get(Event, event_id)
        if row is None or row.state_group is None:
            return None
        before = await self.load(session, row.state_group)
        if row.state_key is not None and not row.rejected_reason:
            before[(row.type, row.state_key)] = event_id
        return before

    # --- events for resolution ---------------------------------------------------------

    async def event_map(
        self, session: AsyncSession, event_ids: Iterable[str]
    ) -> tuple[dict[str, dict[str, Any]], set[str]]:
        """Events plus their full auth chains, and which of them were rejected."""
        events: dict[str, dict[str, Any]] = {}
        rejected: set[str] = set()
        pending = set(event_ids)
        while pending:
            batch = list(pending)[:500]
            pending -= set(batch)
            rows = await session.execute(select(Event).where(Event.event_id.in_(batch)))
            for row in rows.scalars():
                event = json.loads(row.json)
                event["event_id"] = row.event_id
                events[row.event_id] = event
                if row.rejected_reason:
                    rejected.add(row.event_id)
            auth_rows = await session.execute(
                select(EventAuth.auth_event_id).where(EventAuth.event_id.in_(batch))
            )
            pending |= {a for a in auth_rows.scalars() if a not in events}
        return events, rejected

    async def resolve(
        self, session: AsyncSession, version: RoomVersion, state_sets: Sequence[StateIds]
    ) -> StateIds:
        unique = [dict(s) for s in {json.dumps(sorted(s.items())): s for s in state_sets}.values()]
        if len(unique) == 1:
            return unique[0]
        ids = {event_id for s in unique for event_id in s.values()}
        events, rejected = await self.event_map(session, ids)
        return resolve_state(unique, events, version, rejected)
