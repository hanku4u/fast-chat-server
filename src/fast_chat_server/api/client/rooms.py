"""Rooms: creation, membership, sending, state, history, aliases, receipts, typing."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from fast_chat_server.api.deps import Auth, Body, Server, require_self
from fast_chat_server.core.room_versions import get_room_version
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.events import TxnKey, client_may_redact, visible_event
from fast_chat_server.services.serialize import EventSerializer
from fast_chat_server.services.util import int_param
from fast_chat_server.storage.models import CurrentStateEvent, Event, Room

router = APIRouter(prefix="/v3")


# --- creation and membership -------------------------------------------------------------


@router.post("/createRoom")
async def create_room(server: Server, requester: Auth, body: Body) -> dict[str, Any]:
    room_id = await server.rooms.create_room(requester.user_id, body)
    response: dict[str, Any] = {"room_id": room_id}
    if body.get("room_alias_name"):
        response["room_alias"] = f"#{body['room_alias_name']}:{server.settings.server_name}"
    return response


@router.post("/join/{room_id_or_alias}")
async def join_by_id_or_alias(
    server: Server,
    requester: Auth,
    room_id_or_alias: str,
    body: Body,
    server_name: Annotated[list[str] | None, Query()] = None,
    via: Annotated[list[str] | None, Query()] = None,
) -> dict[str, Any]:
    servers = [*(via or []), *(server_name or [])]
    return {"room_id": await server.rooms.join(requester.user_id, room_id_or_alias, servers)}


@router.post("/rooms/{room_id}/join")
async def join_room(server: Server, requester: Auth, room_id: str, body: Body) -> dict[str, Any]:
    return {"room_id": await server.rooms.join(requester.user_id, room_id)}


def _target(body: dict[str, Any]) -> str:
    user_id = body.get("user_id")
    if not isinstance(user_id, str):
        raise MatrixError(400, ErrCode.MISSING_PARAM, "user_id is required")
    return user_id


@router.post("/rooms/{room_id}/invite")
async def invite(server: Server, requester: Auth, room_id: str, body: Body) -> dict[str, Any]:
    await server.rooms.change_membership(
        requester.user_id, room_id, _target(body), "invite", body.get("reason")
    )
    return {}


@router.post("/rooms/{room_id}/leave")
async def leave(server: Server, requester: Auth, room_id: str, body: Body) -> dict[str, Any]:
    await server.rooms.change_membership(
        requester.user_id, room_id, requester.user_id, "leave", body.get("reason")
    )
    return {}


@router.post("/rooms/{room_id}/forget")
async def forget(server: Server, requester: Auth, room_id: str) -> dict[str, Any]:
    async with server.transaction() as session:
        await server.rooms.forget(session, room_id, requester.user_id)
    return {}


@router.post("/rooms/{room_id}/kick")
async def kick(server: Server, requester: Auth, room_id: str, body: Body) -> dict[str, Any]:
    await server.rooms.change_membership(
        requester.user_id, room_id, _target(body), "leave", body.get("reason")
    )
    return {}


@router.post("/rooms/{room_id}/ban")
async def ban(server: Server, requester: Auth, room_id: str, body: Body) -> dict[str, Any]:
    await server.rooms.change_membership(
        requester.user_id, room_id, _target(body), "ban", body.get("reason")
    )
    return {}


@router.post("/rooms/{room_id}/unban")
async def unban(server: Server, requester: Auth, room_id: str, body: Body) -> dict[str, Any]:
    await server.rooms.change_membership(
        requester.user_id, room_id, _target(body), "leave", body.get("reason")
    )
    return {}


@router.get("/joined_rooms")
async def joined_rooms(server: Server, requester: Auth) -> dict[str, Any]:
    async with server.db.read() as session:
        return {"joined_rooms": await server.rooms.joined_rooms(session, requester.user_id)}


# --- sending -------------------------------------------------------------------------------


@router.put("/rooms/{room_id}/send/{event_type}/{txn_id}")
async def send_event(
    server: Server, requester: Auth, room_id: str, event_type: str, txn_id: str, body: Body
) -> dict[str, Any]:
    txn = TxnKey(requester.user_id, requester.device_id, txn_id)
    async with server.transaction() as session:
        existing = await server.events.lookup_txn(session, txn)
        if existing is not None:
            return {"event_id": existing}
        event = await server.events.create_event(
            session,
            room_id=room_id,
            sender=requester.user_id,
            event_type=event_type,
            content=body,
            txn=txn,
        )
    return {"event_id": event["event_id"]}


@router.put("/rooms/{room_id}/redact/{event_id}/{txn_id}")
async def redact(
    server: Server, requester: Auth, room_id: str, event_id: str, txn_id: str, body: Body
) -> dict[str, Any]:
    txn = TxnKey(requester.user_id, requester.device_id, txn_id)
    content: dict[str, Any] = {"redacts": event_id}
    if isinstance(body.get("reason"), str):
        content["reason"] = body["reason"]
    async with server.transaction() as session:
        existing = await server.events.lookup_txn(session, txn)
        if existing is not None:
            return {"event_id": existing}
        room = await server.events.get_room(session, room_id)
        version = get_room_version(room.room_version)
        target = await session.get(Event, event_id)
        if target is not None and target.room_id == room_id:
            state = await server.events.current_state(session, room_id)
            if not client_may_redact(requester.user_id, target.sender, state, version):
                raise MatrixError(
                    403, ErrCode.FORBIDDEN, "You don't have permission to redact this event"
                )
        extra = None if version.redacts_in_content else {"redacts": event_id}
        event = await server.events.create_event(
            session,
            room_id=room_id,
            sender=requester.user_id,
            event_type="m.room.redaction",
            content=content,
            txn=txn,
            extra=extra,
        )
    return {"event_id": event["event_id"]}


@router.put("/rooms/{room_id}/state/{event_type}")
@router.put("/rooms/{room_id}/state/{event_type}/{state_key}")
async def put_state(
    server: Server, requester: Auth, room_id: str, event_type: str, body: Body, state_key: str = ""
) -> dict[str, Any]:
    if event_type == "m.room.member":
        raise MatrixError(403, ErrCode.FORBIDDEN, "Use the membership endpoints")
    async with server.transaction() as session:
        if event_type == "m.room.canonical_alias":
            for alias in [body.get("alias"), *(body.get("alt_aliases") or [])]:
                if alias:
                    resolved = await server.rooms.resolve_alias(session, str(alias))
                    if resolved != room_id:
                        raise MatrixError(400, ErrCode.BAD_STATE, f"{alias} points elsewhere")
        event = await server.events.create_event(
            session,
            room_id=room_id,
            sender=requester.user_id,
            event_type=event_type,
            content=body,
            state_key=state_key,
        )
    return {"event_id": event["event_id"]}


# --- reading -------------------------------------------------------------------------------


async def _check_can_read(server: Server, session: Any, room_id: str, user_id: str) -> None:
    await server.sync.visibility_cap(session, room_id, user_id)


@router.get("/rooms/{room_id}/state")
async def get_state(server: Server, requester: Auth, room_id: str) -> list[dict[str, Any]]:
    async with server.db.read() as session:
        await _check_can_read(server, session, room_id, requester.user_id)
        rows = list(
            (
                await session.execute(
                    select(Event)
                    .join(CurrentStateEvent, CurrentStateEvent.event_id == Event.event_id)
                    .where(CurrentStateEvent.room_id == room_id)
                )
            ).scalars()
        )
        return await EventSerializer().serialize(session, rows)


@router.get("/rooms/{room_id}/state/{event_type}")
@router.get("/rooms/{room_id}/state/{event_type}/{state_key}")
async def get_state_event(
    server: Server,
    requester: Auth,
    room_id: str,
    event_type: str,
    state_key: str = "",
    format: str = "content",
) -> dict[str, Any]:
    async with server.db.read() as session:
        await _check_can_read(server, session, room_id, requester.user_id)
        row = (
            await session.execute(
                select(Event)
                .join(CurrentStateEvent, CurrentStateEvent.event_id == Event.event_id)
                .where(
                    CurrentStateEvent.room_id == room_id,
                    CurrentStateEvent.type == event_type,
                    CurrentStateEvent.state_key == state_key,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "State event not found")
        event = (await EventSerializer().serialize(session, [row]))[0]
    return event if format == "event" else dict(event["content"])


@router.get("/rooms/{room_id}/members")
async def members(
    server: Server,
    requester: Auth,
    room_id: str,
    membership: str | None = None,
    not_membership: str | None = None,
) -> dict[str, Any]:
    async with server.db.read() as session:
        await _check_can_read(server, session, room_id, requester.user_id)
        query = (
            select(Event)
            .join(CurrentStateEvent, CurrentStateEvent.event_id == Event.event_id)
            .where(CurrentStateEvent.room_id == room_id, CurrentStateEvent.type == "m.room.member")
        )
        if membership:
            query = query.where(CurrentStateEvent.membership == membership)
        if not_membership:
            query = query.where(CurrentStateEvent.membership != not_membership)
        rows = list((await session.execute(query)).scalars())
        return {"chunk": await EventSerializer().serialize(session, rows)}


@router.get("/rooms/{room_id}/joined_members")
async def joined_members(server: Server, requester: Auth, room_id: str) -> dict[str, Any]:
    async with server.db.read() as session:
        await server.rooms.require_membership(session, room_id, requester.user_id)
        state = await server.events.current_state(session, room_id)
    joined = {}
    for (event_type, key), event in state.items():
        if event_type == "m.room.member" and event["content"].get("membership") == "join":
            joined[key] = {
                "display_name": event["content"].get("displayname"),
                "avatar_url": event["content"].get("avatar_url"),
            }
    return {"joined": joined}


@router.get("/rooms/{room_id}/messages")
async def messages(
    server: Server,
    requester: Auth,
    room_id: str,
    dir: str = "b",
    limit: int = 10,
    from_: str | None = Query(None, alias="from"),
    to: str | None = None,
) -> dict[str, Any]:
    return await server.sync.messages(
        requester, room_id, from_token=from_, to_token=to, direction=dir, limit=limit
    )


@router.get("/rooms/{room_id}/event/{event_id}")
async def get_event(server: Server, requester: Auth, room_id: str, event_id: str) -> dict[str, Any]:
    async with server.db.read() as session:
        cap = await server.sync.visibility_cap(session, room_id, requester.user_id)
        row = (
            await session.execute(
                select(Event).where(
                    Event.event_id == event_id, Event.room_id == room_id, visible_event()
                )
            )
        ).scalar_one_or_none()
        if row is None or (cap is not None and row.stream_ordering > cap):
            raise MatrixError(404, ErrCode.NOT_FOUND, "Event not found")
        return (
            await EventSerializer().serialize(
                session, [row], user_id=requester.user_id, device_id=requester.device_id
            )
        )[0]


@router.get("/rooms/{room_id}/context/{event_id}")
async def context(
    server: Server, requester: Auth, room_id: str, event_id: str, limit: int = 10
) -> dict[str, Any]:
    return await server.sync.context(requester, room_id, event_id, limit)


# --- ephemeral ----------------------------------------------------------------------------


@router.put("/rooms/{room_id}/typing/{user_id}")
async def typing(
    server: Server, requester: Auth, room_id: str, user_id: str, body: Body
) -> dict[str, Any]:
    require_self(requester, user_id)
    async with server.db.read() as session:
        await server.rooms.require_membership(session, room_id, user_id)
    await server.typing.set_typing(
        room_id, user_id, bool(body.get("typing")), int_param(body.get("timeout"), "timeout", 30000)
    )
    return {}


RECEIPT_TYPES = ("m.read", "m.read.private", "m.fully_read")


@router.post("/rooms/{room_id}/receipt/{receipt_type}/{event_id}")
async def receipt(
    server: Server, requester: Auth, room_id: str, receipt_type: str, event_id: str, body: Body
) -> dict[str, Any]:
    if receipt_type not in RECEIPT_TYPES:
        raise MatrixError(400, ErrCode.INVALID_PARAM, f"Unknown receipt type {receipt_type}")
    async with server.db.read() as session:
        await server.rooms.require_membership(session, room_id, requester.user_id)
    if receipt_type == "m.fully_read":
        await server.user_data.set_account_data(
            requester.user_id, room_id, "m.fully_read", {"event_id": event_id}
        )
    else:
        await server.user_data.set_receipt(
            room_id, requester.user_id, receipt_type, event_id, str(body.get("thread_id", ""))
        )
    return {}


@router.post("/rooms/{room_id}/read_markers")
async def read_markers(server: Server, requester: Auth, room_id: str, body: Body) -> dict[str, Any]:
    async with server.db.read() as session:
        await server.rooms.require_membership(session, room_id, requester.user_id)
    if body.get("m.fully_read"):
        await server.user_data.set_account_data(
            requester.user_id, room_id, "m.fully_read", {"event_id": body["m.fully_read"]}
        )
    for receipt_type in ("m.read", "m.read.private"):
        if body.get(receipt_type):
            await server.user_data.set_receipt(
                room_id, requester.user_id, receipt_type, str(body[receipt_type])
            )
    return {}


# --- aliases and directory -------------------------------------------------------------------


@router.get("/directory/room/{room_alias}")
async def get_alias(server: Server, room_alias: str) -> dict[str, Any]:
    async with server.db.read() as session:
        room_id, servers = await server.rooms.resolve_alias_servers(session, room_alias)
    return {"room_id": room_id, "servers": servers}


@router.put("/directory/room/{room_alias}")
async def put_alias(server: Server, requester: Auth, room_alias: str, body: Body) -> dict[str, Any]:
    room_id = body.get("room_id")
    if not isinstance(room_id, str):
        raise MatrixError(400, ErrCode.MISSING_PARAM, "room_id is required")
    async with server.transaction() as session:
        await server.rooms.require_membership(session, room_id, requester.user_id)
        await server.rooms.create_alias(session, room_alias, room_id, requester.user_id)
    return {}


@router.delete("/directory/room/{room_alias}")
async def delete_alias(server: Server, requester: Auth, room_alias: str) -> dict[str, Any]:
    async with server.transaction() as session:
        await server.rooms.delete_alias(session, room_alias, requester.user_id, requester.is_admin)
    return {}


@router.get("/directory/list/room/{room_id}")
async def get_visibility(server: Server, room_id: str) -> dict[str, Any]:
    async with server.db.read() as session:
        room = await server.events.get_room(session, room_id)
    return {"visibility": "public" if room.is_public else "private"}


@router.put("/directory/list/room/{room_id}")
async def set_visibility(
    server: Server, requester: Auth, room_id: str, body: Body
) -> dict[str, Any]:
    visibility = body.get("visibility")
    if visibility not in ("public", "private"):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "visibility must be public or private")
    async with server.transaction() as session:
        await server.rooms.set_directory_visibility(
            session, room_id, requester, visibility == "public"
        )
    return {}


async def _public_rooms(server: Server, limit: int | None, search: str | None) -> dict[str, Any]:
    async with server.db.read() as session:
        rooms = list(
            (await session.execute(select(Room).where(Room.is_public.is_(True)))).scalars()
        )
        chunk = []
        for room in rooms:
            state = await server.events.current_state(session, room.room_id)

            def content(
                event_type: str, state: dict[tuple[str, str], Any] = state
            ) -> dict[str, Any]:
                event = state.get((event_type, ""))
                return dict(event["content"]) if event else {}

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
                "world_readable": content("m.room.history_visibility").get("history_visibility")
                == "world_readable",
                "guest_can_join": content("m.room.guest_access").get("guest_access") == "can_join",
                "join_rule": content("m.room.join_rules").get("join_rule", "invite"),
            }
            for key, (event_type, field) in {
                "name": ("m.room.name", "name"),
                "topic": ("m.room.topic", "topic"),
                "avatar_url": ("m.room.avatar", "url"),
                "canonical_alias": ("m.room.canonical_alias", "alias"),
            }.items():
                if content(event_type).get(field):
                    entry[key] = content(event_type)[field]
            if search and search.lower() not in json.dumps(entry).lower():
                continue
            chunk.append(entry)
    chunk.sort(key=lambda e: -int(e["num_joined_members"]))
    total = len(chunk)
    if limit:
        chunk = chunk[:limit]
    return {"chunk": chunk, "total_room_count_estimate": total}


@router.get("/publicRooms")
async def public_rooms(server: Server, limit: int | None = None) -> dict[str, Any]:
    return await _public_rooms(server, limit, None)


@router.post("/publicRooms")
async def search_public_rooms(server: Server, requester: Auth, body: Body) -> dict[str, Any]:
    term = (body.get("filter") or {}).get("generic_search_term")
    return await _public_rooms(server, int_param(body.get("limit"), "limit", 0) or None, term)
