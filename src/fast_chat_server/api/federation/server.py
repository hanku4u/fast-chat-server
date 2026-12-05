"""Server-Server API endpoints (``/_matrix/federation``)."""

from __future__ import annotations

import json
import logging
from collections import deque
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from fast_chat_server.api.deps import Body, Server
from fast_chat_server.core.ids import InvalidIdError, RoomAlias, UserID
from fast_chat_server.core.signing import SignatureError
from fast_chat_server.core.state_res import auth_chain
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.federation.auth import Origin
from fast_chat_server.federation.inbound import PduError
from fast_chat_server.services.events import load_event_json, pdu_without_id
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import (
    CurrentStateEvent,
    Event,
    EventEdge,
    FederationInboundTxn,
    Room,
    RoomMembership,
)
from fast_chat_server.storage.models import (
    RoomAlias as RoomAliasRow,
)

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_PDUS = 50
MAX_EDUS = 100
# Inbound transaction IDs are kept a day (senders retry for far less), and pruned
# at most once an hour per process.
TXN_RETENTION_MS = 24 * 3600 * 1000
TXN_PRUNE_INTERVAL_MS = 3600 * 1000


async def _origin_joined_now(session: Any, origin: str, room_id: str) -> bool:
    row = (
        await session.execute(
            select(CurrentStateEvent.state_key)
            .where(
                CurrentStateEvent.room_id == room_id,
                CurrentStateEvent.type == "m.room.member",
                CurrentStateEvent.state_key.endswith(f":{origin}"),
                CurrentStateEvent.membership == "join",
            )
            .limit(1)
        )
    ).first()
    return row is not None


async def _origin_joined_at(server: Any, session: Any, origin: str, event_id: str) -> bool:
    """Whether the origin had a joined member in the state before or at an event."""
    member_events: set[str] = set()
    for state in (
        await server.state.before(session, event_id),
        await server.state.after(session, event_id),
    ):
        if state:
            member_events |= {
                member_event
                for (event_type, state_key), member_event in state.items()
                if event_type == "m.room.member" and state_key.endswith(f":{origin}")
            }
    if not member_events:
        return False
    row = (
        await session.execute(
            select(RoomMembership.event_id)
            .where(
                RoomMembership.event_id.in_(member_events),
                RoomMembership.membership == "join",
            )
            .limit(1)
        )
    ).first()
    return row is not None


async def _require_in_room(
    server: Any, session: Any, origin: str, room_id: str, at_event: str | None = None
) -> Room:
    """The origin may read from the room if one of its users is joined to it now, or,
    for reads about one event, was joined at that event (so a server that left can
    still read the history it was part of, and nothing after)."""
    room: Room | None = await session.get(Room, room_id)
    if room is None:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown room")
    if await _origin_joined_now(session, origin, room_id):
        return room
    if at_event is not None and await _origin_joined_at(server, session, origin, at_event):
        return room
    raise MatrixError(403, ErrCode.FORBIDDEN, "Your server is not in this room")


def _pdu(row: Event) -> dict[str, Any]:
    return pdu_without_id(load_event_json(row.json, row.event_id))


# --- transactions ------------------------------------------------------------------


@router.put("/v1/send/{txn_id}")
async def send_transaction(
    server: Server, origin: Origin, txn_id: str, body: Body
) -> dict[str, Any]:
    pdus = body.get("pdus") or []
    edus = body.get("edus") or []
    if not isinstance(pdus, list) or not isinstance(edus, list):
        raise MatrixError(400, ErrCode.BAD_JSON, "pdus and edus must be lists")
    if len(pdus) > MAX_PDUS or len(edus) > MAX_EDUS:
        raise MatrixError(400, ErrCode.TOO_LARGE, "Too many PDUs or EDUs")
    inbound = server.federation.inbound
    # A retry can arrive while the original is still being processed: one at a time,
    # and the second gets the stored answer.
    async with inbound.transaction_lock(origin, txn_id):
        async with server.db.read() as session:
            seen = await session.get(FederationInboundTxn, (origin, txn_id))
        if seen is not None:
            return dict(json.loads(seen.response))
        response = await _process_transaction(server, origin, pdus, edus)
        await _store_transaction(server, origin, txn_id, response)
    return response


async def _process_transaction(
    server: Any, origin: str, pdus: list[Any], edus: list[Any]
) -> dict[str, Any]:
    inbound = server.federation.inbound
    results: dict[str, Any] = {}
    for pdu in pdus:
        room_id = pdu.get("room_id") if isinstance(pdu, dict) else None
        version = await inbound.accepts_pdus_for(room_id) if isinstance(room_id, str) else None
        if version is None:
            continue  # rooms we aren't in, or that were shut down: dropped (spec allows)
        event: dict[str, Any] = {}
        outcome = "accepted"
        try:
            event = await inbound.verified(pdu, version)
            results[event["event_id"]] = {}
            await inbound.handle_pdu(origin, event, version)
        except (PduError, SignatureError) as exc:
            event_id = event.get("event_id") or pdu.get("event_id") or "unknown"
            results[str(event_id)] = {"error": str(exc)}
            outcome = "rejected"
        server.metrics.federation_pdus_received.labels(origin, outcome).inc()
    for edu in edus:
        if not isinstance(edu, dict):
            continue
        try:
            await inbound.handle_edu(origin, edu)
        except Exception:  # EDUs are best effort: never fail the PDUs with them
            logger.exception("ignoring EDU %s from %s", edu.get("edu_type"), origin)
    return {"pdus": results}


async def _store_transaction(
    server: Any, origin: str, txn_id: str, response: dict[str, Any]
) -> None:
    """Remember the answer for retries, and now and then forget old transactions."""
    now = now_ms()
    try:
        async with server.transaction() as session:
            session.add(
                FederationInboundTxn(
                    origin=origin, txn_id=txn_id, response=json.dumps(response), received_ts=now
                )
            )
    except IntegrityError:
        # Another worker processed the same transaction concurrently. Handling PDUs
        # is idempotent, so both answers are valid.
        pass
    inbound = server.federation.inbound
    if now - inbound.last_txn_prune_ms >= TXN_PRUNE_INTERVAL_MS:
        inbound.last_txn_prune_ms = now
        async with server.transaction() as session:
            await session.execute(
                delete(FederationInboundTxn).where(
                    FederationInboundTxn.received_ts < now - TXN_RETENTION_MS
                )
            )


# --- reading events and state --------------------------------------------------------


@router.get("/v1/event/{event_id}")
async def get_event(server: Server, origin: Origin, event_id: str) -> dict[str, Any]:
    async with server.db.read() as session:
        row = await session.get(Event, event_id)
        if row is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown event")
        await _require_in_room(server, session, origin, row.room_id, at_event=event_id)
    return {
        "origin": server.settings.server_name,
        "origin_server_ts": now_ms(),
        "pdus": [_pdu(row)],
    }


async def _state_at(
    server: Any, origin: str, room_id: str, event_id: str
) -> tuple[set[str], set[str]]:
    async with server.db.read() as session:
        row = await session.get(Event, event_id)
        if row is None or row.room_id != room_id:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown event")
        await _require_in_room(server, session, origin, room_id, at_event=event_id)
        before = await server.state.before(session, event_id)
        if before is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "State at this event is unknown")
        state_ids = set(before.values())
        events, _ = await server.state.event_map(session, state_ids)
    return state_ids, auth_chain(state_ids, events) - state_ids


@router.get("/v1/state_ids/{room_id}")
async def state_ids(server: Server, origin: Origin, room_id: str, event_id: str) -> dict[str, Any]:
    state, chain = await _state_at(server, origin, room_id, event_id)
    return {"pdu_ids": sorted(state), "auth_chain_ids": sorted(chain)}


@router.get("/v1/state/{room_id}")
async def state(server: Server, origin: Origin, room_id: str, event_id: str) -> dict[str, Any]:
    state, chain = await _state_at(server, origin, room_id, event_id)
    async with server.db.read() as session:
        rows = await server.events.get_events(session, state | chain)
    return {
        "pdus": [_pdu(rows[i]) for i in sorted(state) if i in rows],
        "auth_chain": [_pdu(rows[i]) for i in sorted(chain) if i in rows],
    }


@router.get("/v1/event_auth/{room_id}/{event_id}")
async def event_auth(server: Server, origin: Origin, room_id: str, event_id: str) -> dict[str, Any]:
    async with server.db.read() as session:
        await _require_in_room(server, session, origin, room_id, at_event=event_id)
        events, _ = await server.state.event_map(session, [event_id])
        if event_id not in events:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown event")
        chain = auth_chain([event_id], events)
        rows = await server.events.get_events(session, chain)
    return {"auth_chain": [_pdu(rows[i]) for i in sorted(chain) if i in rows]}


async def _walk_back(
    session: Any, room_id: str, start: list[str], stop: set[str], limit: int
) -> list[Event]:
    """Breadth-first over prev_events from ``start`` (exclusive of ``stop``)."""
    queue = deque(start)
    seen: set[str] = set(stop)
    out: list[Event] = []
    while queue and len(out) < limit:
        event_id = queue.popleft()
        if event_id in seen:
            continue
        seen.add(event_id)
        row = await session.get(Event, event_id)
        if row is None or row.room_id != room_id or row.outlier:
            continue
        out.append(row)
        prevs = await session.execute(
            select(EventEdge.prev_event_id).where(EventEdge.event_id == event_id)
        )
        queue.extend(prevs.scalars())
    return out


@router.get("/v1/backfill/{room_id}")
async def backfill(
    server: Server,
    origin: Origin,
    room_id: str,
    v: Annotated[list[str], Query()],
    limit: int = 10,
) -> dict[str, Any]:
    async with server.db.read() as session:
        await _require_in_room(server, session, origin, room_id)
        rows = await _walk_back(session, room_id, v, set(), min(max(limit, 1), 100))
    return {
        "origin": server.settings.server_name,
        "origin_server_ts": now_ms(),
        "pdus": [_pdu(r) for r in rows],
    }


@router.post("/v1/get_missing_events/{room_id}")
async def get_missing_events(
    server: Server, origin: Origin, room_id: str, body: Body
) -> dict[str, Any]:
    limit = min(int(body.get("limit") or 10), 50)
    earliest = {str(e) for e in body.get("earliest_events") or []}
    latest = [str(e) for e in body.get("latest_events") or []]
    async with server.db.read() as session:
        await _require_in_room(server, session, origin, room_id)
        start: list[str] = []
        for event_id in latest:
            prevs = await session.execute(
                select(EventEdge.prev_event_id).where(EventEdge.event_id == event_id)
            )
            start.extend(prevs.scalars())
        rows = await _walk_back(session, room_id, start, earliest | set(latest), limit)
    rows.sort(key=lambda r: (r.depth, r.stream_ordering))
    return {"events": [_pdu(r) for r in rows]}


# --- membership handshakes -----------------------------------------------------------


@router.get("/v1/make_join/{room_id}/{user_id}")
async def make_join(
    server: Server,
    origin: Origin,
    room_id: str,
    user_id: str,
    ver: Annotated[list[str] | None, Query()] = None,
) -> dict[str, Any]:
    return await server.federation.membership.make_membership(
        origin, "join", room_id, user_id, ver or ["1"]
    )


@router.put("/v2/send_join/{room_id}/{event_id}")
async def send_join(
    server: Server, origin: Origin, room_id: str, event_id: str, body: Body
) -> dict[str, Any]:
    return await server.federation.membership.send_membership(
        origin, "join", room_id, event_id, body
    )


@router.get("/v1/make_leave/{room_id}/{user_id}")
async def make_leave(server: Server, origin: Origin, room_id: str, user_id: str) -> dict[str, Any]:
    return await server.federation.membership.make_membership(origin, "leave", room_id, user_id, [])


@router.put("/v2/send_leave/{room_id}/{event_id}")
async def send_leave(
    server: Server, origin: Origin, room_id: str, event_id: str, body: Body
) -> dict[str, Any]:
    return await server.federation.membership.send_membership(
        origin, "leave", room_id, event_id, body
    )


@router.put("/v2/invite/{room_id}/{event_id}")
async def invite(
    server: Server, origin: Origin, room_id: str, event_id: str, body: Body
) -> dict[str, Any]:
    return await server.federation.membership.on_invite(origin, body, room_id, event_id)


# --- queries -------------------------------------------------------------------------


@router.get("/v1/query/directory")
async def query_directory(server: Server, origin: Origin, room_alias: str) -> dict[str, Any]:
    try:
        alias = RoomAlias.parse(room_alias)
    except InvalidIdError as exc:
        raise MatrixError(400, ErrCode.INVALID_PARAM, str(exc)) from None
    if alias.server_name != server.settings.server_name:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Not an alias of this server")
    async with server.db.read() as session:
        row = await session.get(RoomAliasRow, room_alias)
        if row is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Room alias not found")
        servers = await server.federation.outbound.servers_in_room(session, row.room_id)
    return {"room_id": row.room_id, "servers": [server.settings.server_name, *sorted(servers)]}


@router.get("/v1/query/profile")
async def query_profile(
    server: Server, origin: Origin, user_id: str, field: str | None = None
) -> dict[str, Any]:
    if UserID.parse(user_id).server_name != server.settings.server_name:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Not a user of this server")
    async with server.db.read() as session:
        profile = await server.rooms.profile(session, user_id)
    if field is not None:
        return {field: profile[field]} if field in profile else {}
    return profile
