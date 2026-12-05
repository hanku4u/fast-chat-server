"""``/sync`` (v3, long-polling) and room timeline pagination.

Tokens:

* sync tokens ``s{main}_{typing}``: "everything up to main stream position
  ``main`` and typing serial ``typing`` has been seen".
* pagination tokens ``t{pos}``: a point in a room's timeline just after stream
  position ``pos``. ``dir=b`` returns events at or before ``pos``; ``dir=f``
  returns events after it. Sync tokens are accepted wherever ``t`` tokens are.

History visibility is treated as "shared" in this prototype: members see the
whole room history, and users who left see it up to the point they left.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.events import MAIN_STREAM, load_event_json, visible_event
from fast_chat_server.services.serialize import EventSerializer, strip_state
from fast_chat_server.storage.models import (
    AccountData,
    CurrentStateEvent,
    Event,
    ForgottenRoom,
    Receipt,
)
from fast_chat_server.storage.streams import current_stream_position

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer
    from fast_chat_server.services.auth import Requester

DEFAULT_TIMELINE_LIMIT = 10
MAX_TIMELINE_LIMIT = 100
MAX_TIMEOUT_MS = 60_000
INVITE_STATE_TYPES = {
    "m.room.create",
    "m.room.join_rules",
    "m.room.name",
    "m.room.avatar",
    "m.room.canonical_alias",
    "m.room.encryption",
    "m.room.topic",
}

_SYNC_TOKEN = re.compile(r"^s(\d+)_(\d+)$")
_PAGE_TOKEN = re.compile(r"^t(-?\d+)$")


@dataclass(frozen=True)
class SyncToken:
    main: int
    typing: int

    def __str__(self) -> str:
        return f"s{self.main}_{self.typing}"

    @classmethod
    def parse(cls, token: str) -> SyncToken:
        match = _SYNC_TOKEN.match(token)
        if not match:
            raise MatrixError(400, ErrCode.INVALID_PARAM, "Invalid sync token")
        return cls(int(match[1]), int(match[2]))


def parse_page_token(token: str) -> int:
    if match := _PAGE_TOKEN.match(token):
        return int(match[1])
    return SyncToken.parse(token).main


def timeline_limit(filter_json: dict[str, Any] | None) -> int:
    try:
        limit = int(
            (filter_json or {})
            .get("room", {})
            .get("timeline", {})
            .get("limit", DEFAULT_TIMELINE_LIMIT)
        )
    except (TypeError, ValueError, AttributeError):
        limit = DEFAULT_TIMELINE_LIMIT
    return max(1, min(limit, MAX_TIMELINE_LIMIT))


def room_filter(filter_json: dict[str, Any] | None) -> tuple[set[str] | None, set[str]]:
    room = (filter_json or {}).get("room", {}) if isinstance(filter_json, dict) else {}
    rooms = room.get("rooms")
    return (set(rooms) if isinstance(rooms, list) else None, set(room.get("not_rooms", []) or []))


class SyncService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    # --- /sync --------------------------------------------------------------------

    async def sync(
        self,
        requester: Requester,
        *,
        since: str | None,
        timeout_ms: int,
        filter_json: dict[str, Any] | None,
        full_state: bool,
    ) -> dict[str, Any]:
        with self.server.tracing.span(
            "sync", {"matrix.initial": since is None, "matrix.timeout_ms": timeout_ms}
        ):
            return await self._sync(requester, since, timeout_ms, filter_json, full_state)

    async def _sync(
        self,
        requester: Requester,
        since: str | None,
        timeout_ms: int,
        filter_json: dict[str, Any] | None,
        full_state: bool,
    ) -> dict[str, Any]:
        since_token = SyncToken.parse(since) if since else None
        deadline = time.monotonic() + min(max(timeout_ms, 0), MAX_TIMEOUT_MS) / 1000
        notifier = self.server.notifier
        while True:
            generation = notifier.generation
            result, has_changes = await self._compute(
                requester, since_token, filter_json, full_state
            )
            remaining = deadline - time.monotonic()
            if since_token is None or full_state or has_changes or remaining <= 0:
                return result
            if not await notifier.wait(generation, remaining):
                return result

    async def _compute(
        self,
        requester: Requester,
        since: SyncToken | None,
        filter_json: dict[str, Any] | None,
        full_state: bool,
    ) -> tuple[dict[str, Any], bool]:
        user_id = requester.user_id
        limit = timeline_limit(filter_json)
        include_rooms, exclude_rooms = room_filter(filter_json)
        typing = self.server.typing
        typing_serial = typing.serial
        serializer = EventSerializer()

        async with self.server.db.read() as session:
            to_pos = await current_stream_position(session, MAIN_STREAM)
            since_pos = since.main if since else None
            memberships = (
                await session.execute(
                    select(
                        CurrentStateEvent.room_id,
                        CurrentStateEvent.membership,
                        Event.event_id,
                        Event.stream_ordering,
                        Event.json,
                    )
                    .join(Event, Event.event_id == CurrentStateEvent.event_id)
                    .where(
                        CurrentStateEvent.type == "m.room.member",
                        CurrentStateEvent.state_key == user_id,
                        Event.stream_ordering <= to_pos,
                    )
                )
            ).all()

            forgotten = await forgotten_rooms(session, user_id)
            join: dict[str, Any] = {}
            invite: dict[str, Any] = {}
            leave: dict[str, Any] = {}
            for room_id, membership, event_id, member_pos, member_json in memberships:
                if room_id in exclude_rooms or (
                    include_rooms is not None and room_id not in include_rooms
                ):
                    continue
                if membership == "join":
                    newly_joined = since_pos is None or member_pos > since_pos or full_state
                    room = await self._joined_room(
                        session,
                        serializer,
                        requester,
                        room_id,
                        None if newly_joined else since_pos,
                        to_pos,
                        limit,
                        since.typing if since and not newly_joined else None,
                    )
                    if room is not None:
                        join[room_id] = room
                elif membership == "invite":
                    if since_pos is None or member_pos > since_pos:
                        invite[room_id] = {
                            "invite_state": {
                                "events": await self._invite_state(
                                    session, room_id, load_event_json(member_json, event_id)
                                )
                            }
                        }
                elif (
                    membership in ("leave", "ban")
                    and since_pos is not None
                    and member_pos > since_pos
                    and forgotten.get(room_id) != event_id
                ):
                    leave[room_id] = await self._left_room(
                        session, serializer, requester, room_id, since_pos, member_pos, limit
                    )

            account_data = await self._account_data(session, user_id, "", since_pos, to_pos)

        response: dict[str, Any] = {
            "next_batch": str(SyncToken(to_pos, typing_serial)),
            "rooms": {"join": join, "invite": invite, "leave": leave, "knock": {}},
            "account_data": {"events": account_data},
            "presence": {"events": []},
            "to_device": {"events": []},
            "device_lists": {"changed": [], "left": []},
            "device_one_time_keys_count": {},
        }
        has_changes = bool(join or invite or leave or account_data)
        return response, has_changes

    async def _timeline(
        self, session: AsyncSession, room_id: str, after: int | None, upto: int, limit: int
    ) -> tuple[list[Event], bool]:
        query = select(Event).where(
            Event.room_id == room_id, Event.stream_ordering <= upto, visible_event()
        )
        if after is not None:
            query = query.where(Event.stream_ordering > after)
        rows = list(
            (
                await session.execute(query.order_by(Event.stream_ordering.desc()).limit(limit + 1))
            ).scalars()
        )
        limited = len(rows) > limit
        return list(reversed(rows[:limit])), limited

    async def _joined_room(
        self,
        session: AsyncSession,
        serializer: EventSerializer,
        requester: Requester,
        room_id: str,
        since_pos: int | None,
        to_pos: int,
        limit: int,
        since_typing: int | None,
    ) -> dict[str, Any] | None:
        timeline, limited = await self._timeline(session, room_id, since_pos, to_pos, limit)
        if since_pos is None and timeline and timeline[0].type != "m.room.create":
            # A full timeline that doesn't reach back to the room's creation: history
            # exists that this server hasn't got (a room joined over federation). Mark
            # the gap so clients keep prev_batch and fetch it with /messages (which
            # backfills). Without it, matrix-js-sdk drops prev_batch for a room it
            # already knew, such as one the user had been invited to.
            limited = True
        timeline_ids = {e.event_id for e in timeline}
        first_pos = timeline[0].stream_ordering if timeline else to_pos + 1

        state_query = (
            select(Event)
            .join(CurrentStateEvent, CurrentStateEvent.event_id == Event.event_id)
            .where(CurrentStateEvent.room_id == room_id, Event.stream_ordering < first_pos)
        )
        if since_pos is not None:
            state_query = state_query.where(Event.stream_ordering > since_pos)
        if since_pos is None or limited:
            state_rows = [
                e
                for e in (await session.execute(state_query)).scalars()
                if e.event_id not in timeline_ids
            ]
        else:
            state_rows = []

        ephemeral = []
        typing = self.server.typing
        if since_typing is None or typing.changed_since(room_id, since_typing):
            users = typing.typing_users(room_id)
            if users or since_typing is not None:
                ephemeral.append({"type": "m.typing", "content": {"user_ids": users}})
        receipt_query = select(Receipt).where(
            Receipt.room_id == room_id,
            Receipt.stream_id <= to_pos,
            # Private receipts are only for the user who sent them.
            or_(Receipt.receipt_type != "m.read.private", Receipt.user_id == requester.user_id),
        )
        if since_pos is not None:
            receipt_query = receipt_query.where(Receipt.stream_id > since_pos)
        receipts = list((await session.execute(receipt_query)).scalars())
        if receipts:
            content: dict[str, Any] = {}
            for r in receipts:
                entry: dict[str, Any] = {"ts": r.ts}
                if r.thread_id:
                    entry["thread_id"] = r.thread_id
                content.setdefault(r.event_id, {}).setdefault(r.receipt_type, {})[r.user_id] = entry
            ephemeral.append({"type": "m.receipt", "content": content})

        room_account_data = await self._account_data(
            session, requester.user_id, room_id, since_pos, to_pos
        )
        if since_pos is not None and not (timeline or state_rows or ephemeral or room_account_data):
            return None

        result: dict[str, Any] = {
            "timeline": {
                "events": await serializer.serialize(
                    session,
                    timeline,
                    user_id=requester.user_id,
                    device_id=requester.device_id,
                    include_room_id=False,
                ),
                "limited": limited,
                "prev_batch": f"t{first_pos - 1}",
            },
            "state": {
                "events": await serializer.serialize(session, state_rows, include_room_id=False)
            },
            "ephemeral": {"events": ephemeral},
            "account_data": {"events": room_account_data},
            "unread_notifications": {"notification_count": 0, "highlight_count": 0},
        }
        if since_pos is None:
            result["summary"] = await self._summary(session, room_id, requester.user_id)
        return result

    async def _left_room(
        self,
        session: AsyncSession,
        serializer: EventSerializer,
        requester: Requester,
        room_id: str,
        since_pos: int,
        leave_pos: int,
        limit: int,
    ) -> dict[str, Any]:
        timeline, limited = await self._timeline(session, room_id, since_pos, leave_pos, limit)
        first_pos = timeline[0].stream_ordering if timeline else leave_pos
        return {
            "timeline": {
                "events": await serializer.serialize(
                    session,
                    timeline,
                    user_id=requester.user_id,
                    device_id=requester.device_id,
                    include_room_id=False,
                ),
                "limited": limited,
                "prev_batch": f"t{first_pos - 1}",
            },
            "state": {"events": []},
            "account_data": {"events": []},
        }

    async def _summary(self, session: AsyncSession, room_id: str, user_id: str) -> dict[str, Any]:
        rows = (
            await session.execute(
                select(CurrentStateEvent.state_key, CurrentStateEvent.membership).where(
                    CurrentStateEvent.room_id == room_id,
                    CurrentStateEvent.type == "m.room.member",
                )
            )
        ).all()
        joined = [u for u, m in rows if m == "join"]
        invited = [u for u, m in rows if m == "invite"]
        heroes = sorted(u for u in joined + invited if u != user_id)[:5]
        return {
            "m.heroes": heroes,
            "m.joined_member_count": len(joined),
            "m.invited_member_count": len(invited),
        }

    async def _invite_state(
        self, session: AsyncSession, room_id: str, invite_event: dict[str, Any]
    ) -> list[dict[str, Any]]:
        remote_state = (invite_event.get("unsigned") or {}).get("invite_room_state")
        if isinstance(remote_state, list):  # an invite from another server
            stripped = [e for e in remote_state if isinstance(e, dict)]
            return [*stripped, strip_state(invite_event)]
        state = await self.server.events.current_state(session, room_id)
        events = [strip_state(e) for (t, _), e in state.items() if t in INVITE_STATE_TYPES]
        sender_member = state.get(("m.room.member", invite_event["sender"]))
        if sender_member:
            events.append(strip_state(sender_member))
        events.append(strip_state(invite_event))
        return events

    async def _account_data(
        self, session: AsyncSession, user_id: str, room_id: str, since_pos: int | None, to_pos: int
    ) -> list[dict[str, Any]]:
        query = select(AccountData.type, AccountData.content).where(
            AccountData.user_id == user_id,
            AccountData.room_id == room_id,
            AccountData.stream_id <= to_pos,
        )
        if since_pos is not None:
            query = query.where(AccountData.stream_id > since_pos)
        return [{"type": t, "content": json.loads(c)} for t, c in await session.execute(query)]

    # --- pagination -----------------------------------------------------------------

    async def visibility_cap(self, session: AsyncSession, room_id: str, user_id: str) -> int | None:
        """Highest stream position the user may see (None = no limit). Raises if none."""
        row = (
            await session.execute(
                select(CurrentStateEvent.membership, Event.stream_ordering, Event.event_id)
                .join(Event, Event.event_id == CurrentStateEvent.event_id)
                .where(
                    CurrentStateEvent.room_id == room_id,
                    CurrentStateEvent.type == "m.room.member",
                    CurrentStateEvent.state_key == user_id,
                )
            )
        ).one_or_none()
        if row is None or row[0] not in ("join", "leave", "ban"):
            raise MatrixError(403, ErrCode.FORBIDDEN, "You are not in this room")
        membership, pos, event_id = row
        if membership == "join":
            return None
        forgotten = await session.get(ForgottenRoom, (user_id, room_id))
        if forgotten is not None and forgotten.membership_event_id == event_id:
            raise MatrixError(403, ErrCode.FORBIDDEN, "You have forgotten this room")
        return int(pos)

    async def messages(
        self,
        requester: Requester,
        room_id: str,
        *,
        from_token: str | None,
        to_token: str | None,
        direction: str,
        limit: int,
    ) -> dict[str, Any]:
        if direction not in ("b", "f"):
            raise MatrixError(400, ErrCode.INVALID_PARAM, "dir must be 'b' or 'f'")
        limit = max(1, min(limit, MAX_TIMELINE_LIMIT))
        response = await self._messages_page(
            requester, room_id, from_token, to_token, direction, limit
        )
        if direction == "b" and "end" not in response and not to_token:
            # We ran out of history: older events may be on another server.
            backfill = self.server.federation.backfill
            async with self.server.db.read() as session:
                more = await backfill.has_more(session, room_id)
            if more and await backfill.backfill(room_id, limit - len(response["chunk"])):
                response = await self._messages_page(
                    requester, room_id, from_token, to_token, direction, limit
                )
        return response

    async def _messages_page(
        self,
        requester: Requester,
        room_id: str,
        from_token: str | None,
        to_token: str | None,
        direction: str,
        limit: int,
    ) -> dict[str, Any]:
        serializer = EventSerializer()
        async with self.server.db.read() as session:
            cap = await self.visibility_cap(session, room_id, requester.user_id)
            current = await current_stream_position(session, MAIN_STREAM)
            query = select(Event).where(Event.room_id == room_id, visible_event())
            if cap is not None:
                query = query.where(Event.stream_ordering <= cap)
            if direction == "b":
                start = parse_page_token(from_token) if from_token else current
                query = query.where(Event.stream_ordering <= start)
                if to_token:
                    query = query.where(Event.stream_ordering > parse_page_token(to_token))
                query = query.order_by(Event.stream_ordering.desc())
            else:
                # Backfilled history has negative positions.
                start = parse_page_token(from_token) if from_token else -(2**62)
                query = query.where(Event.stream_ordering > start)
                if to_token:
                    query = query.where(Event.stream_ordering <= parse_page_token(to_token))
                query = query.order_by(Event.stream_ordering.asc())
            rows = list((await session.execute(query.limit(limit))).scalars())
            chunk = await serializer.serialize(
                session, rows, user_id=requester.user_id, device_id=requester.device_id
            )
            # Member events of the senders, so clients can show names (lazy loading).
            senders = {r.sender for r in rows}
            state_rows: list[Event] = []
            if senders:
                state_rows = list(
                    (
                        await session.execute(
                            select(Event)
                            .join(CurrentStateEvent, CurrentStateEvent.event_id == Event.event_id)
                            .where(
                                CurrentStateEvent.room_id == room_id,
                                CurrentStateEvent.type == "m.room.member",
                                CurrentStateEvent.state_key.in_(senders),
                            )
                        )
                    ).scalars()
                )
            state = await serializer.serialize(session, state_rows)

        response: dict[str, Any] = {"chunk": chunk, "start": f"t{start}", "state": state}
        if len(rows) == limit:
            last = rows[-1].stream_ordering
            response["end"] = f"t{last - 1}" if direction == "b" else f"t{last}"
        return response

    async def context(
        self, requester: Requester, room_id: str, event_id: str, limit: int
    ) -> dict[str, Any]:
        limit = max(0, min(limit, MAX_TIMELINE_LIMIT))
        serializer = EventSerializer()
        async with self.server.db.read() as session:
            cap = await self.visibility_cap(session, room_id, requester.user_id)
            target = (
                await session.execute(
                    select(Event).where(
                        Event.event_id == event_id, Event.room_id == room_id, visible_event()
                    )
                )
            ).scalar_one_or_none()
            if target is None or (cap is not None and target.stream_ordering > cap):
                raise MatrixError(404, ErrCode.NOT_FOUND, "Event not found")
            pos = target.stream_ordering
            before_n, after_n = limit // 2, limit - limit // 2
            base = select(Event).where(Event.room_id == room_id, visible_event())
            if cap is not None:
                base = base.where(Event.stream_ordering <= cap)
            before = list(
                (
                    await session.execute(
                        base.where(Event.stream_ordering < pos)
                        .order_by(Event.stream_ordering.desc())
                        .limit(before_n)
                    )
                ).scalars()
            )
            after = list(
                (
                    await session.execute(
                        base.where(Event.stream_ordering > pos)
                        .order_by(Event.stream_ordering.asc())
                        .limit(after_n)
                    )
                ).scalars()
            )
            # The state at the last event returned (current state if it's unknown).
            last = after[-1] if after else target
            state_ids = await self.server.state.after(session, last.event_id)
            if state_ids is not None:
                state_query = select(Event).where(Event.event_id.in_(list(state_ids.values())))
            else:
                state_query = (
                    select(Event)
                    .join(CurrentStateEvent, CurrentStateEvent.event_id == Event.event_id)
                    .where(CurrentStateEvent.room_id == room_id)
                )
            state_rows = list((await session.execute(state_query)).scalars())
            kwargs: dict[str, Any] = {
                "user_id": requester.user_id,
                "device_id": requester.device_id,
            }
            result = {
                "event": (await serializer.serialize(session, [target], **kwargs))[0],
                "events_before": await serializer.serialize(session, before, **kwargs),
                "events_after": await serializer.serialize(session, after, **kwargs),
                "state": await serializer.serialize(session, state_rows),
                "start": f"t{(before[-1].stream_ordering if before else pos) - 1}",
                "end": f"t{after[-1].stream_ordering if after else pos}",
            }
        return result


async def forgotten_rooms(session: AsyncSession, user_id: str) -> dict[str, str]:
    """Rooms the user forgot: room ID -> the membership event they forgot at."""
    rows = await session.execute(
        select(ForgottenRoom.room_id, ForgottenRoom.membership_event_id).where(
            ForgottenRoom.user_id == user_id
        )
    )
    return {room_id: event_id for room_id, event_id in rows.all()}
