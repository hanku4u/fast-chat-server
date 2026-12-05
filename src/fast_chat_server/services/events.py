"""Creating, authorising and persisting local events.

All writes for a room happen inside ``Database.write()`` transactions. On
Postgres, ``SELECT ... FOR UPDATE`` on the room row serialises event creation
per room, so ``prev_events``/``depth`` and current state stay consistent with
several workers. (SQLite already has a single writer.)
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.core.auth_rules import (
    AuthError,
    auth_types_for_event,
    check_auth_rules,
    get_named_level,
    get_user_power_level,
)
from fast_chat_server.core.canonical_json import encode_canonical_json
from fast_chat_server.core.hashing import compute_event_id, hash_and_sign_event
from fast_chat_server.core.room_versions import RoomVersion, get_room_version
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.observability import event_type_label
from fast_chat_server.services.notifier import request_wake
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import (
    CurrentStateEvent,
    Event,
    EventAuth,
    EventEdge,
    EventTxnId,
    Room,
    RoomForwardExtremity,
    RoomMembership,
)
from fast_chat_server.storage.streams import allocate_stream_positions

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

MAIN_STREAM = "main"
# Session-info key listing events persisted in a transaction (dispatched after commit).
NEW_EVENTS_KEY = "fcs_new_events"
MAX_PREV_EVENTS = 10
MAX_EVENT_BYTES = 65536

StateMap = dict[tuple[str, str], dict[str, Any]]
# (signed event, room state before it) → the event with more signatures
Cosign = Callable[[dict[str, Any], "StateMap"], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class TxnKey:
    user_id: str
    device_id: str
    txn_id: str


def visible_event() -> ColumnElement[bool]:
    """Events clients may see: in the DAG, accepted, and not soft-failed."""
    return and_(
        Event.outlier.is_(False), Event.rejected_reason.is_(None), Event.soft_failed.is_(False)
    )


def load_event_json(row_json: str, event_id: str) -> dict[str, Any]:
    event: dict[str, Any] = json.loads(row_json)
    event["event_id"] = event_id
    return event


def pdu_without_id(event: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in event.items() if k != "event_id"}


class EventService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    # --- reads ---------------------------------------------------------------------

    async def get_room(self, session: AsyncSession, room_id: str, *, lock: bool = False) -> Room:
        query = select(Room).where(Room.room_id == room_id)
        if lock and session.get_bind().dialect.name == "postgresql":
            query = query.with_for_update()
        room = (await session.execute(query)).scalar_one_or_none()
        if room is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Room not found")
        return room

    async def current_state(self, session: AsyncSession, room_id: str) -> StateMap:
        rows = await session.execute(
            select(Event.event_id, Event.json)
            .join(CurrentStateEvent, CurrentStateEvent.event_id == Event.event_id)
            .where(CurrentStateEvent.room_id == room_id)
        )
        state: StateMap = {}
        for event_id, raw in rows:
            event = load_event_json(raw, event_id)
            state[(event["type"], event["state_key"])] = event
        return state

    async def get_events(self, session: AsyncSession, event_ids: Iterable[str]) -> dict[str, Event]:
        ids = list(set(event_ids))
        if not ids:
            return {}
        rows = await session.execute(select(Event).where(Event.event_id.in_(ids)))
        return {row.event_id: row for row in rows.scalars()}

    async def membership(self, session: AsyncSession, room_id: str, user_id: str) -> str | None:
        return (
            await session.execute(
                select(CurrentStateEvent.membership).where(
                    CurrentStateEvent.room_id == room_id,
                    CurrentStateEvent.type == "m.room.member",
                    CurrentStateEvent.state_key == user_id,
                )
            )
        ).scalar_one_or_none()

    async def lookup_txn(self, session: AsyncSession, txn: TxnKey) -> str | None:
        return (
            await session.execute(
                select(EventTxnId.event_id).where(
                    EventTxnId.user_id == txn.user_id,
                    EventTxnId.device_id == txn.device_id,
                    EventTxnId.txn_id == txn.txn_id,
                )
            )
        ).scalar_one_or_none()

    # --- writes ----------------------------------------------------------------------

    async def prepare_event(
        self,
        session: AsyncSession,
        *,
        room_id: str,
        sender: str,
        event_type: str,
        content: dict[str, Any],
        state_key: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], Room, RoomVersion, StateMap]:
        """Build an unsigned event on top of the room's current state and authorise it.

        Used for local events and for join/leave templates for other servers.
        Locks the room row (Postgres). Raises MatrixError(403) on auth failure.
        """
        room = await self.get_room(session, room_id, lock=True)
        version = get_room_version(room.room_version)
        state = await self.current_state(session, room_id)

        extremities = list(
            (
                await session.execute(
                    select(RoomForwardExtremity.event_id).where(
                        RoomForwardExtremity.room_id == room_id
                    )
                )
            ).scalars()
        )
        max_depth = (
            await session.execute(select(func.max(Event.depth)).where(Event.room_id == room_id))
        ).scalar_one_or_none() or 0

        event: dict[str, Any] = {
            "room_id": room_id,
            "sender": sender,
            "type": event_type,
            "content": content,
            "origin_server_ts": now_ms(),
            "depth": max_depth + 1,
            "prev_events": sorted(extremities)[:MAX_PREV_EVENTS],
            "auth_events": [],
        }
        if state_key is not None:
            event["state_key"] = state_key
        if extra:
            event.update(extra)
        event["auth_events"] = sorted(
            state[key]["event_id"] for key in auth_types_for_event(event, version) if key in state
        )

        try:
            check_auth_rules(event, state, version)
        except AuthError as exc:
            raise MatrixError(403, ErrCode.FORBIDDEN, str(exc)) from None
        return event, room, version, state

    async def create_event(
        self,
        session: AsyncSession,
        *,
        room_id: str,
        sender: str,
        event_type: str,
        content: dict[str, Any],
        state_key: str | None = None,
        txn: TxnKey | None = None,
        extra: dict[str, Any] | None = None,
        cosign: Cosign | None = None,
    ) -> dict[str, Any]:
        """Build, sign, authorise and persist one event. Returns it (with ``event_id``).

        Must run inside a write transaction. Raises MatrixError(403) on auth failure.
        ``cosign`` gets the signed event before it is stored and returns it with
        more signatures (used for invites to users on other servers).
        """
        event, room, version, state = await self.prepare_event(
            session,
            room_id=room_id,
            sender=sender,
            event_type=event_type,
            content=content,
            state_key=state_key,
            extra=extra,
        )
        self._check_policy(event)
        return await self._persist(session, event, version, state, txn, room, cosign)

    async def create_room_event(
        self, session: AsyncSession, room_id: str, version: RoomVersion, event: dict[str, Any]
    ) -> dict[str, Any]:
        """Persist the m.room.create event of a new room (no prior state)."""
        try:
            check_auth_rules(event, {}, version)
        except AuthError as exc:
            raise MatrixError(400, ErrCode.BAD_JSON, str(exc)) from None
        room = await self.get_room(session, room_id)
        return await self._persist(session, event, version, {}, None, room)

    def _check_policy(self, event: Mapping[str, Any]) -> None:
        if event["type"] == "m.room.encryption" and self.server.settings.encryption == "disabled":
            raise MatrixError(
                403, ErrCode.FORBIDDEN, "End-to-end encryption is disabled on this server"
            )

    async def _persist(
        self,
        session: AsyncSession,
        event: dict[str, Any],
        version: RoomVersion,
        state: StateMap,
        txn: TxnKey | None,
        room: Room,
        cosign: Cosign | None = None,
    ) -> dict[str, Any]:
        settings = self.server.settings
        signed = hash_and_sign_event(event, settings.server_name, self.server.signing_key, version)
        event_id = compute_event_id(signed, version)
        if cosign is not None:
            signed = pdu_without_id(await cosign({**signed, "event_id": event_id}, state))
            if compute_event_id(signed, version) != event_id:
                raise MatrixError(502, ErrCode.UNKNOWN, "The remote server changed the event")
        raw = encode_canonical_json(signed, strict=version.strict_canonicaljson).decode("utf-8")
        if len(raw.encode()) > MAX_EVENT_BYTES:
            raise MatrixError(413, ErrCode.TOO_LARGE, "Event is too large")

        stream = await allocate_stream_positions(session, MAIN_STREAM)
        state_key = signed.get("state_key")
        replaces = None
        if state_key is not None:
            previous = state.get((signed["type"], state_key))
            replaces = previous["event_id"] if previous else None
        before_group = await self.server.state.current_group(session, room)

        session.add(
            Event(
                event_id=event_id,
                room_id=signed["room_id"],
                type=signed["type"],
                state_key=state_key,
                sender=signed["sender"],
                origin_server_ts=signed["origin_server_ts"],
                depth=signed["depth"],
                stream_ordering=stream,
                json=raw,
                outlier=False,
                replaces_state=replaces,
                state_group=before_group,
            )
        )
        await session.flush()
        if state_key is not None:
            after = await self.server.state.load(session, before_group)
            after[(signed["type"], state_key)] = event_id
            room.current_state_group = await self.server.state.store(
                session, room.room_id, after, prev_group=before_group
            )
        for prev in signed["prev_events"]:
            session.add(EventEdge(event_id=event_id, prev_event_id=prev))
        for auth in signed["auth_events"]:
            session.add(EventAuth(event_id=event_id, auth_event_id=auth))
        # Only the extremities this event references stop being tips: with more than
        # MAX_PREV_EVENTS of them, the rest stay for a later event to merge.
        await session.execute(
            delete(RoomForwardExtremity).where(
                RoomForwardExtremity.room_id == signed["room_id"],
                RoomForwardExtremity.event_id.in_(signed["prev_events"]),
            )
        )
        session.add(RoomForwardExtremity(room_id=signed["room_id"], event_id=event_id))

        if state_key is not None:
            membership = (
                signed["content"].get("membership") if signed["type"] == "m.room.member" else None
            )
            await session.execute(
                delete(CurrentStateEvent).where(
                    CurrentStateEvent.room_id == signed["room_id"],
                    CurrentStateEvent.type == signed["type"],
                    CurrentStateEvent.state_key == state_key,
                )
            )
            session.add(
                CurrentStateEvent(
                    room_id=signed["room_id"],
                    type=signed["type"],
                    state_key=state_key,
                    event_id=event_id,
                    membership=membership,
                )
            )
            if membership is not None:
                session.add(
                    RoomMembership(
                        event_id=event_id,
                        user_id=state_key,
                        room_id=signed["room_id"],
                        sender=signed["sender"],
                        membership=membership,
                    )
                )

        if signed["type"] == "m.room.redaction":
            await self._apply_redaction(session, signed, event_id, version, state)

        if txn is not None:
            session.add(
                EventTxnId(
                    user_id=txn.user_id,
                    device_id=txn.device_id,
                    txn_id=txn.txn_id,
                    event_id=event_id,
                    created_ts=now_ms(),
                )
            )
        await session.flush()
        request_wake(session)
        persisted = {**signed, "event_id": event_id}
        session.info.setdefault(NEW_EVENTS_KEY, []).append(persisted)
        self.server.metrics.events.labels(
            "local", event_type_label(persisted["type"], "state_key" in persisted)
        ).inc()
        return persisted

    async def persist_federated(
        self,
        session: AsyncSession,
        event: dict[str, Any],
        room: Room,
        version: RoomVersion,
        *,
        state_before: dict[tuple[str, str], str] | None,
        rejected_reason: str | None = None,
        soft_failed: bool = False,
    ) -> None:
        """Store an already-signed event from another server (``event`` has ``event_id``).

        ``state_before=None`` stores an outlier: known, but not placed in the DAG
        (auth chains and state received when joining). Otherwise the event joins
        the DAG; if it was accepted, forward extremities and current state move.
        """
        event_id = event["event_id"]
        if await session.get(Event, event_id) is not None:
            return
        outlier = state_before is None
        state_key = event.get("state_key")
        group = None
        if state_before is not None:
            prev_group = None
            for prev in event.get("prev_events", []):
                prev_group = (
                    await session.execute(select(Event.state_group).where(Event.event_id == prev))
                ).scalar_one_or_none()
                if prev_group is not None:
                    break
            group = await self.server.state.store(
                session, room.room_id, state_before, prev_group=prev_group
            )
        session.add(
            Event(
                event_id=event_id,
                room_id=room.room_id,
                type=event["type"],
                state_key=state_key,
                sender=event["sender"],
                origin_server_ts=int(event.get("origin_server_ts", 0)),
                depth=int(event.get("depth", 0)),
                stream_ordering=await allocate_stream_positions(session, MAIN_STREAM),
                json=encode_canonical_json(
                    pdu_without_id(event), strict=version.strict_canonicaljson
                ).decode("utf-8"),
                outlier=outlier,
                rejected_reason=rejected_reason,
                soft_failed=soft_failed,
                replaces_state=(state_before or {}).get((event["type"], state_key))
                if state_key is not None
                else None,
                state_group=group,
            )
        )
        await session.flush()
        for prev in event.get("prev_events", []):
            session.add(EventEdge(event_id=event_id, prev_event_id=prev))
        for auth in event.get("auth_events", []):
            session.add(EventAuth(event_id=event_id, auth_event_id=auth))
        accepted = not rejected_reason and not soft_failed
        if accepted and not outlier:  # what clients see; rejected events aren't counted
            self.server.metrics.events.labels(
                "federation", event_type_label(event["type"], state_key is not None)
            ).inc()
        if event["type"] == "m.room.member" and state_key is not None and not rejected_reason:
            session.add(
                RoomMembership(
                    event_id=event_id,
                    user_id=state_key,
                    room_id=room.room_id,
                    sender=event["sender"],
                    membership=str(event["content"].get("membership")),
                )
            )
        if outlier or not accepted:
            await session.flush()
            return

        prevs = set(event.get("prev_events", []))
        extremities = set(
            (
                await session.execute(
                    select(RoomForwardExtremity.event_id).where(
                        RoomForwardExtremity.room_id == room.room_id
                    )
                )
            ).scalars()
        )
        await session.execute(
            delete(RoomForwardExtremity).where(
                RoomForwardExtremity.room_id == room.room_id,
                RoomForwardExtremity.event_id.in_(prevs),
            )
        )
        session.add(RoomForwardExtremity(room_id=room.room_id, event_id=event_id))
        await session.flush()
        remaining = (extremities - prevs) | {event_id}
        sets = []
        for extremity in sorted(remaining):
            after = await self.server.state.after(session, extremity)
            if after is not None:
                sets.append(after)
        new_state = await self.server.state.resolve(session, version, sets)
        await self.set_current_state(session, room, new_state)

        if event["type"] == "m.room.redaction":
            state = await self.current_state(session, room.room_id)
            await self._apply_redaction(session, event, event_id, version, state)
        await session.flush()
        request_wake(session)
        session.info.setdefault(NEW_EVENTS_KEY, []).append(dict(event))

    async def set_current_state(
        self, session: AsyncSession, room: Room, state: dict[tuple[str, str], str]
    ) -> None:
        """Replace the room's current state (table and state group) with ``state``."""
        current_group = await self.server.state.current_group(session, room)
        room.current_state_group = await self.server.state.store(
            session, room.room_id, state, prev_group=current_group
        )
        rows = await session.execute(
            select(
                CurrentStateEvent.type, CurrentStateEvent.state_key, CurrentStateEvent.event_id
            ).where(CurrentStateEvent.room_id == room.room_id)
        )
        existing = {(t, k): e for t, k, e in rows.all()}
        changed = {k: v for k, v in state.items() if existing.get(k) != v}
        removed = [k for k in existing if k not in state]
        for event_type, state_key in [*changed, *removed]:
            await session.execute(
                delete(CurrentStateEvent).where(
                    CurrentStateEvent.room_id == room.room_id,
                    CurrentStateEvent.type == event_type,
                    CurrentStateEvent.state_key == state_key,
                )
            )
        if changed:
            events = await self.get_events(session, changed.values())
            for (event_type, state_key), event_id in changed.items():
                membership = None
                row = events.get(event_id)
                if event_type == "m.room.member" and row is not None:
                    membership = json.loads(row.json).get("content", {}).get("membership")
                session.add(
                    CurrentStateEvent(
                        room_id=room.room_id,
                        type=event_type,
                        state_key=state_key,
                        event_id=event_id,
                        membership=membership,
                    )
                )
        await session.flush()

    async def _apply_redaction(
        self,
        session: AsyncSession,
        redaction: Mapping[str, Any],
        redaction_id: str,
        version: RoomVersion,
        state: StateMap,
    ) -> None:
        target_id = (
            redaction["content"].get("redacts")
            if version.redacts_in_content
            else redaction.get("redacts")
        )
        if not isinstance(target_id, str):
            return
        target = (
            await session.execute(select(Event).where(Event.event_id == target_id))
        ).scalar_one_or_none()
        if target is None or target.room_id != redaction["room_id"] or target.redacted_by:
            return
        if redaction_allowed(redaction["sender"], target.sender, state, version):
            target.redacted_by = redaction_id


def redaction_allowed(
    sender: str, target_sender: str, state: StateMap, version: RoomVersion
) -> bool:
    """Whether a redaction by ``sender`` applies to an event by ``target_sender``.

    The spec's rule for applying redactions: the redacting user has the ``redact``
    power level, or is on the same server as the original event's sender (that
    server is trusted with its own users' events). Clients are held to a stricter
    rule when they send one: see ``client_may_redact``.
    """
    if _server_of(sender) == _server_of(target_sender):
        return True
    return get_user_power_level(state, sender, version) >= get_named_level(state, "redact", version)


def client_may_redact(
    sender: str, target_sender: str, state: StateMap, version: RoomVersion
) -> bool:
    """A local user may redact their own events, or others' with the redact level."""
    if sender == target_sender:
        return True
    return get_user_power_level(state, sender, version) >= get_named_level(state, "redact", version)


def _server_of(user_id: str) -> str:
    return user_id.split(":", 1)[1] if ":" in user_id else ""
