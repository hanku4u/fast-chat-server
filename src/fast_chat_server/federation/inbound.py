"""Accepting events from other servers (``/send``, joins, backfilled gaps).

For each PDU, in order:

1. Signatures and content hash (a hash mismatch stores the redacted event).
2. Fetch missing auth events; authorise the event against its own auth events.
3. Fill gaps in ``prev_events`` with ``/get_missing_events``; if that isn't
   enough, ask for the state at the missing events (``/state_ids``).
4. State before the event = resolution of the state after each prev event.
   The event must pass auth against it, or it is stored as rejected.
5. Soft failure: an event that fails auth against the room's *current* state is
   stored but not shown to clients.

Network work (steps 1 to 3) happens outside write transactions; step 4 onwards
runs inside one, with the room row locked.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import AsyncIterator, Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from fast_chat_server.core.auth_rules import AuthError, auth_types_for_event, check_auth_rules
from fast_chat_server.core.canonical_json import CanonicalJSONError, encode_canonical_json
from fast_chat_server.core.hashing import compute_event_id
from fast_chat_server.core.ids import InvalidIdError, UserID
from fast_chat_server.core.room_versions import RoomVersion, get_room_version
from fast_chat_server.core.signing import SignatureError
from fast_chat_server.core.state_res import StateIds
from fast_chat_server.federation.client import FederationError, q
from fast_chat_server.services.events import MAX_EVENT_BYTES, load_event_json
from fast_chat_server.services.state import state_after
from fast_chat_server.storage.models import BlockedRoom, Event, Room

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

MISSING_EVENTS_LIMIT = 20
REQUIRED_KEYS = (
    "room_id",
    "sender",
    "type",
    "content",
    "origin_server_ts",
    "depth",
    "prev_events",
    "auth_events",
)


class PduError(Exception):
    pass


def parse_pdu(pdu: Any, version: RoomVersion) -> dict[str, Any]:
    """Validate the shape of a PDU and add its ``event_id``."""
    if not isinstance(pdu, dict):
        raise PduError("PDU is not an object")
    for key in REQUIRED_KEYS:
        if key not in pdu:
            raise PduError(f"PDU is missing {key}")
    if not isinstance(pdu["prev_events"], list) or not isinstance(pdu["auth_events"], list):
        raise PduError("prev_events/auth_events must be lists")
    if not all(isinstance(e, str) for e in pdu["prev_events"] + pdu["auth_events"]):
        raise PduError("prev_events/auth_events must be event IDs")
    if not isinstance(pdu["content"], dict):
        raise PduError("content must be an object")
    for key in ("room_id", "sender", "type"):
        if not isinstance(pdu[key], str):
            raise PduError(f"{key} must be a string")
    for key in ("depth", "origin_server_ts"):
        if not isinstance(pdu[key], int) or isinstance(pdu[key], bool):
            raise PduError(f"{key} must be an integer")
    try:
        UserID.parse(pdu["sender"])
    except InvalidIdError as exc:
        raise PduError(f"invalid sender: {exc}") from None
    event = {k: v for k, v in pdu.items() if k != "event_id"}
    try:
        # Room versions 1-5 allow floats and integers outside the canonical range.
        size = len(encode_canonical_json(event, strict=version.strict_canonicaljson))
        if size > MAX_EVENT_BYTES:
            raise PduError("event is too large")
        event["event_id"] = compute_event_id(event, version)
    except CanonicalJSONError as exc:
        raise PduError(
            f"not valid canonical JSON for room version {version.identifier}: {exc}"
        ) from None
    return event


def _state_map(events: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(e["type"], e["state_key"]): e for e in events if "state_key" in e}


class InboundHandler:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._room_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._txn_locks: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}
        self.last_txn_prune_ms = 0

    @contextlib.asynccontextmanager
    async def transaction_lock(self, origin: str, txn_id: str) -> AsyncIterator[None]:
        """Serialise deliveries of one transaction (a retry racing the original)."""
        key = (origin, txn_id)
        lock, users = self._txn_locks.get(key) or (asyncio.Lock(), 0)
        self._txn_locks[key] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._txn_locks[key]
            if users <= 1:
                del self._txn_locks[key]
            else:
                self._txn_locks[key] = (lock, users - 1)

    @property
    def _client(self) -> Any:
        return self.server.federation.client

    @property
    def _keyring(self) -> Any:
        return self.server.federation.keyring

    # --- helpers -----------------------------------------------------------------------

    async def _known(self, event_ids: Iterable[str]) -> set[str]:
        ids = list(set(event_ids))
        if not ids:
            return set()
        async with self.server.db.read() as session:
            rows = await session.execute(select(Event.event_id).where(Event.event_id.in_(ids)))
            return set(rows.scalars())

    async def _outliers(self, event_ids: Iterable[str]) -> set[str]:
        """Those of ``event_ids`` stored without a place in the DAG (no state there)."""
        ids = list(set(event_ids))
        if not ids:
            return set()
        async with self.server.db.read() as session:
            rows = await session.execute(
                select(Event.event_id).where(Event.event_id.in_(ids), Event.outlier.is_(True))
            )
            return set(rows.scalars())

    async def _load(self, event_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        async with self.server.db.read() as session:
            rows = await self.server.events.get_events(session, event_ids)
        return {i: load_event_json(r.json, i) for i, r in rows.items()}

    async def room_version(self, room_id: str) -> RoomVersion | None:
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
        return get_room_version(room.room_version) if room else None

    async def accepts_pdus_for(self, room_id: str) -> RoomVersion | None:
        """The room's version if inbound PDUs for it are handled: a room we know that
        an admin hasn't shut down."""
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
            if room is None or await session.get(BlockedRoom, room_id) is not None:
                return None
        return get_room_version(room.room_version)

    async def verified(self, pdu: Any, version: RoomVersion) -> dict[str, Any]:
        event = parse_pdu(pdu, version)
        checked: dict[str, Any] = await self._keyring.verify_event(event, version)
        if checked is not event:
            checked = {**checked, "event_id": event["event_id"]}
        return checked

    async def fetch_event(self, origin: str, event_id: str, version: RoomVersion) -> dict[str, Any]:
        body = await self._client.get_json(origin, f"/_matrix/federation/v1/event/{q(event_id)}")
        pdus = body.get("pdus") or []
        if len(pdus) != 1:
            raise PduError(f"bad /event response for {event_id}")
        event = await self.verified(pdus[0], version)
        if event["event_id"] != event_id:
            raise PduError(f"{origin} returned a different event for {event_id}")
        return event

    # --- outliers (auth chains, state) ----------------------------------------------------

    async def store_outliers(
        self, room: Room, events: Iterable[dict[str, Any]], origin: str | None = None
    ) -> None:
        """Store verified events as outliers, authorising each against its auth events.

        Missing auth events are fetched from ``origin`` when given.
        """
        version = get_room_version(room.room_version)
        pending = {e["event_id"]: e for e in events}
        pending = {k: v for k, v in pending.items() if k not in await self._known(pending)}
        if origin is not None:
            wanted = {a for e in pending.values() for a in e["auth_events"]} - set(pending)
            for missing in wanted - await self._known(wanted):
                try:
                    event = await self.fetch_event(origin, missing, version)
                except (FederationError, PduError, SignatureError) as exc:
                    logger.info("could not fetch auth event %s: %s", missing, exc)
                    continue
                pending[missing] = event
        ordered = sorted(pending.values(), key=lambda e: (int(e.get("depth", 0)), e["event_id"]))
        async with self.server.transaction() as session:
            db_room = await self.server.events.get_room(session, room.room_id, lock=True)
            for event in ordered:
                auth_ids = event["auth_events"]
                rows = await self.server.events.get_events(session, auth_ids)
                auth = _state_map(
                    load_event_json(r.json, i) for i, r in rows.items() if not r.rejected_reason
                )
                reason = None
                try:
                    if len(rows) != len(set(auth_ids)):
                        raise AuthError("missing auth events")
                    check_auth_rules(event, auth, version)
                except AuthError as exc:
                    reason = str(exc)
                await self.server.events.persist_federated(
                    session, event, db_room, version, state_before=None, rejected_reason=reason
                )

    # --- PDUs in the room DAG ---------------------------------------------------------------

    async def handle_pdu(self, origin: str, event: dict[str, Any], version: RoomVersion) -> None:
        """Process one verified PDU (from ``verified``). Rejected events are stored,
        then PduError is raised so the sender can be told."""
        with self.server.tracing.span(
            "federation.handle_pdu",
            {"matrix.origin": origin, "matrix.event_type": event.get("type")},
        ):
            async with self._room_locks[event["room_id"]]:
                await self._process(origin, event, version, fetch_missing=True)

    async def _process(
        self, origin: str, event: dict[str, Any], version: RoomVersion, *, fetch_missing: bool
    ) -> None:
        room_id = event["room_id"]
        if event["event_id"] in await self._known([event["event_id"]]):
            return
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
        if room is None:
            raise PduError("this server is not in the room")

        # Auth events we don't have yet.
        missing_auth = set(event["auth_events"]) - await self._known(event["auth_events"])
        if missing_auth:
            fetched = []
            for auth_id in missing_auth:
                try:
                    fetched.append(await self.fetch_event(origin, auth_id, version))
                except (FederationError, PduError, SignatureError) as exc:
                    logger.info("missing auth event %s: %s", auth_id, exc)
            await self.store_outliers(room, fetched, origin)

        # Gaps in the DAG.
        prevs = event["prev_events"]
        missing_prev = set(prevs) - await self._known(prevs)
        if missing_prev and fetch_missing:
            await self._get_missing_events(origin, room, event, version)
            missing_prev = set(prevs) - await self._known(prevs)
        # Prev events we have no state for: unknown ones, and outliers (stored from
        # an auth chain, so outside the DAG). Ask the origin for the state there.
        stateless = missing_prev | await self._outliers(set(prevs) - missing_prev)
        extra_state: dict[str, StateIds] = {}
        for prev_id in sorted(stateless):
            try:
                extra_state[prev_id] = await self._state_after_remote(
                    origin, room, prev_id, version
                )
            except FederationError as exc:
                raise PduError(
                    f"could not get the state at {prev_id} from {origin}: {exc}"
                ) from None

        async with self.server.transaction() as session:
            db_room = await self.server.events.get_room(session, room_id, lock=True)
            sets: list[StateIds] = []
            for prev_id in prevs:
                if prev_id in extra_state:
                    sets.append(extra_state[prev_id])
                    continue
                after = await self.server.state.after(session, prev_id)
                if after is not None:
                    sets.append(after)
            if not sets:
                raise PduError("cannot determine the state before this event")
            before = await self.server.state.resolve(session, version, sets)
            reason = await self._auth_reason(session, event, version, before)
            soft_failed = False
            if reason is None:
                current = await self.server.state.load(
                    session, await self.server.state.current_group(session, db_room)
                )
                soft_failed = await self._auth_reason(session, event, version, current) is not None
            await self.server.events.persist_federated(
                session,
                event,
                db_room,
                version,
                state_before=before,
                rejected_reason=reason,
                soft_failed=soft_failed,
            )
        if reason is not None:
            raise PduError(f"rejected: {reason}")

    async def _auth_reason(
        self, session: Any, event: dict[str, Any], version: RoomVersion, state: StateIds
    ) -> str | None:
        """Why ``event`` fails auth against its auth events and ``state`` (None if it passes)."""
        ids = set(event["auth_events"]) | {
            state[k] for k in auth_types_for_event(event, version) if k in state
        }
        rows = await self.server.events.get_events(session, ids)
        loaded = {i: load_event_json(r.json, i) for i, r in rows.items() if not r.rejected_reason}
        try:
            # 1. Against the event's own auth events (all must be known and accepted).
            own = [loaded.get(a) for a in event["auth_events"]]
            if any(e is None for e in own):
                raise AuthError("auth events are missing or rejected")
            own_map = _state_map(e for e in own if e is not None)
            if len(own_map) != len(own):
                raise AuthError("duplicate auth events")
            allowed = auth_types_for_event(event, version)
            if any(k not in allowed for k in own_map):
                raise AuthError("unexpected auth event type")
            check_auth_rules(event, own_map, version)
            # 2. Against the given state.
            state_map = {k: loaded[state[k]] for k in allowed if k in state and state[k] in loaded}
            check_auth_rules(event, state_map, version)
        except AuthError as exc:
            return str(exc)
        return None

    async def _get_missing_events(
        self, origin: str, room: Room, event: dict[str, Any], version: RoomVersion
    ) -> None:
        async with self.server.db.read() as session:
            from fast_chat_server.storage.models import RoomForwardExtremity

            earliest = list(
                (
                    await session.execute(
                        select(RoomForwardExtremity.event_id).where(
                            RoomForwardExtremity.room_id == room.room_id
                        )
                    )
                ).scalars()
            )
        try:
            body = await self._client.post_json(
                origin,
                f"/_matrix/federation/v1/get_missing_events/{q(room.room_id)}",
                {
                    "earliest_events": earliest,
                    "latest_events": [event["event_id"]],
                    "limit": MISSING_EVENTS_LIMIT,
                    "min_depth": 0,
                },
            )
        except FederationError as exc:
            logger.info("get_missing_events from %s failed: %s", origin, exc)
            return
        found = []
        for pdu in body.get("events") or []:
            try:
                found.append(await self.verified(pdu, version))
            except (PduError, SignatureError) as exc:
                logger.info("bad missing event from %s: %s", origin, exc)
        for missing in sorted(found, key=lambda e: (int(e.get("depth", 0)), e["event_id"])):
            try:
                await self._process(origin, missing, version, fetch_missing=False)
            except PduError as exc:
                logger.info("missing event %s: %s", missing["event_id"], exc)

    async def _state_after_remote(
        self, origin: str, room: Room, event_id: str, version: RoomVersion
    ) -> StateIds:
        """Ask ``origin`` for the state at ``event_id``; store what we lack as outliers."""
        body = await self._client.get_json(
            origin,
            f"/_matrix/federation/v1/state_ids/{q(room.room_id)}",
            query={"event_id": event_id},
        )
        state_ids = list(body.get("pdu_ids") or [])
        auth_ids = list(body.get("auth_chain_ids") or [])
        wanted = set(state_ids) | set(auth_ids) | {event_id}
        fetched = []
        for missing in wanted - await self._known(wanted):
            try:
                fetched.append(await self.fetch_event(origin, missing, version))
            except (FederationError, PduError, SignatureError) as exc:
                logger.info("could not fetch state event %s: %s", missing, exc)
        await self.store_outliers(room, fetched, origin)
        events = await self._load([*state_ids, event_id])
        before = {
            (e["type"], e["state_key"]): i
            for i, e in events.items()
            if i in state_ids and "state_key" in e
        }
        prev = events.get(event_id)
        return state_after(prev, before) if prev else before

    # --- EDUs ------------------------------------------------------------------------------

    async def handle_edu(self, origin: str, edu: dict[str, Any]) -> None:
        """Apply one EDU. EDUs are best effort: malformed ones are ignored."""
        edu_type = edu.get("edu_type")
        content = edu.get("content")
        if not isinstance(content, dict):
            return
        if edu_type == "m.typing":
            room_id, user_id = content.get("room_id"), content.get("user_id")
            if not isinstance(room_id, str) or not isinstance(user_id, str):
                return
            if not _from_server(user_id, origin):
                return
            async with self.server.db.read() as session:
                membership = await self.server.events.membership(session, room_id, user_id)
            if membership == "join":
                await self.server.typing.set_typing(
                    room_id, user_id, bool(content.get("typing")), 30_000, remote=True
                )
        elif edu_type == "m.receipt":
            for room_id, by_type in content.items():
                if not isinstance(by_type, dict):
                    continue
                for receipt_type, by_user in by_type.items():
                    # Private receipts never leave their user's server.
                    if receipt_type != "m.read" or not isinstance(by_user, dict):
                        continue
                    for user_id, data in by_user.items():
                        if not _from_server(user_id, origin) or not isinstance(data, dict):
                            continue
                        async with self.server.db.read() as session:
                            membership = await self.server.events.membership(
                                session, room_id, user_id
                            )
                        event_ids = data.get("event_ids")
                        if membership != "join" or not isinstance(event_ids, list) or not event_ids:
                            continue
                        receipt_data = data.get("data")
                        thread = (
                            receipt_data.get("thread_id")
                            if isinstance(receipt_data, dict)
                            else None
                        )
                        await self.server.user_data.set_receipt(
                            room_id,
                            user_id,
                            receipt_type,
                            str(event_ids[-1]),
                            str(thread or ""),
                            remote=True,
                        )


def _from_server(user_id: Any, origin: str) -> bool:
    """Whether ``user_id`` is a valid user ID on ``origin``."""
    if not isinstance(user_id, str):
        return False
    try:
        return UserID.parse(user_id).server_name == origin
    except InvalidIdError:
        return False
