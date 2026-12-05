"""Room summaries and the space hierarchy (GET /_matrix/client/v1/rooms/{id}/hierarchy).

A space is a room whose m.room.create content has ``type: "m.space"``; its
``m.space.child`` state events (state key = the child's room ID, content with a
non-empty ``via`` list) name the rooms in it. The hierarchy walks those links
breadth first from a root, listing only rooms the requester may see.

Only rooms this server knows (has state for) are listed. Children on other
servers that this server isn't in are skipped; the federation hierarchy API
is not implemented.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.storage.models import BlockedRoom, CurrentStateEvent, Room

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

StateMap = dict[tuple[str, str], dict[str, Any]]

# Bounds on one walk, whatever the client asks for.
MAX_DEPTH = 10
MAX_ROOMS = 500
MAX_LIMIT = 100
DEFAULT_LIMIT = 50


def _content(state: StateMap, event_type: str) -> dict[str, Any]:
    event = state.get((event_type, ""))
    return dict(event["content"]) if event else {}


def room_type(state: StateMap) -> str | None:
    value = _content(state, "m.room.create").get("type")
    return value if isinstance(value, str) else None


def space_children(state: StateMap, *, suggested_only: bool = False) -> list[dict[str, Any]]:
    """The valid m.space.child events of a room, in display order: by ``order``
    (when it is a short printable string), then by when they were sent, then by ID."""
    children = []
    for (event_type, state_key), event in state.items():
        content = event.get("content") or {}
        if event_type != "m.space.child" or not state_key.startswith("!"):
            continue
        via = content.get("via")
        if not isinstance(via, list) or not via:
            continue  # no via: the child was removed
        if suggested_only and content.get("suggested") is not True:
            continue
        children.append(event)

    def key(event: dict[str, Any]) -> tuple[int, str, int, str]:
        order = event["content"].get("order")
        valid = (
            isinstance(order, str)
            and 0 < len(order) <= 50
            and all(0x20 <= ord(ch) <= 0x7E for ch in order)
        )
        return (
            0 if valid else 1,
            order if valid else "",
            int(event.get("origin_server_ts") or 0),
            event["state_key"],
        )

    return sorted(children, key=key)


def _stripped(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": event["type"],
        "state_key": event["state_key"],
        "content": event.get("content") or {},
        "sender": event.get("sender"),
        "origin_server_ts": event.get("origin_server_ts"),
    }


async def room_summary(session: AsyncSession, room: Room, state: StateMap) -> dict[str, Any]:
    """The public summary of a room, as the room directory and the hierarchy give it."""
    joined = await session.scalar(
        select(func.count())
        .select_from(CurrentStateEvent)
        .where(
            CurrentStateEvent.room_id == room.room_id,
            CurrentStateEvent.type == "m.room.member",
            CurrentStateEvent.membership == "join",
        )
    )
    entry: dict[str, Any] = {
        "room_id": room.room_id,
        "num_joined_members": joined or 0,
        "world_readable": _content(state, "m.room.history_visibility").get("history_visibility")
        == "world_readable",
        "guest_can_join": _content(state, "m.room.guest_access").get("guest_access") == "can_join",
        "join_rule": _content(state, "m.room.join_rules").get("join_rule", "invite"),
    }
    for key, (event_type, field) in {
        "name": ("m.room.name", "name"),
        "topic": ("m.room.topic", "topic"),
        "avatar_url": ("m.room.avatar", "url"),
        "canonical_alias": ("m.room.canonical_alias", "alias"),
    }.items():
        value = _content(state, event_type).get(field)
        if value:
            entry[key] = value
    kind = room_type(state)
    if kind:
        entry["room_type"] = kind
    return entry


class SpaceService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    @staticmethod
    def _accessible(state: StateMap, user_id: str, joined: set[str]) -> bool:
        """Whether a user may see a room's summary: they are in it or invited, it is
        public, knockable or world readable, or it is restricted to a room they are in."""
        member = state.get(("m.room.member", user_id))
        if member and member["content"].get("membership") in ("join", "invite"):
            return True
        if (
            _content(state, "m.room.history_visibility").get("history_visibility")
            == "world_readable"
        ):
            return True
        rules = _content(state, "m.room.join_rules")
        join_rule = rules.get("join_rule", "invite")
        if join_rule in ("public", "knock"):
            return True
        if join_rule in ("restricted", "knock_restricted"):
            for allow in rules.get("allow") or []:
                if (
                    isinstance(allow, dict)
                    and allow.get("type") == "m.room_membership"
                    and allow.get("room_id") in joined
                ):
                    return True
        return False

    async def hierarchy(
        self,
        user_id: str,
        root_id: str,
        *,
        suggested_only: bool = False,
        max_depth: int | None = None,
        limit: int | None = None,
        from_token: str | None = None,
    ) -> dict[str, Any]:
        depth_limit = MAX_DEPTH if max_depth is None else min(max(max_depth, 0), MAX_DEPTH)
        page = DEFAULT_LIMIT if not limit or limit < 1 else min(limit, MAX_LIMIT)
        try:
            offset = int(from_token) if from_token else 0
            if offset < 0:
                raise ValueError
        except ValueError:
            raise MatrixError(400, ErrCode.INVALID_PARAM, "Unknown pagination token") from None

        rooms: list[dict[str, Any]] = []
        async with self.server.db.read() as session:
            joined = set(await self.server.rooms.joined_rooms(session, user_id))
            root = await session.get(Room, root_id)
            if root is None or await session.get(BlockedRoom, root_id) is not None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Room not found")
            root_state = await self.server.events.current_state(session, root_id)
            if not self._accessible(root_state, user_id, joined):
                raise MatrixError(403, ErrCode.FORBIDDEN, "You may not see the rooms in this space")

            # Breadth first, each room once. A room's children are walked only when
            # it is a space and the depth allows.
            queue: list[tuple[Room, StateMap, int]] = [(root, root_state, 0)]
            seen = {root_id}
            while queue and len(rooms) < MAX_ROOMS:
                room, state, depth = queue.pop(0)
                is_space = room_type(state) == "m.space"
                children = space_children(state, suggested_only=suggested_only) if is_space else []
                entry = await room_summary(session, room, state)
                entry["children_state"] = [_stripped(event) for event in children]
                rooms.append(entry)
                if depth >= depth_limit:
                    continue
                for event in children:
                    child_id = event["state_key"]
                    if child_id in seen:
                        continue
                    seen.add(child_id)
                    child = await session.get(Room, child_id)
                    if child is None or await session.get(BlockedRoom, child_id) is not None:
                        continue
                    child_state = await self.server.events.current_state(session, child_id)
                    if self._accessible(child_state, user_id, joined):
                        queue.append((child, child_state, depth + 1))

        response: dict[str, Any] = {"rooms": rooms[offset : offset + page]}
        if offset + page < len(rooms):
            response["next_batch"] = str(offset + page)
        return response
