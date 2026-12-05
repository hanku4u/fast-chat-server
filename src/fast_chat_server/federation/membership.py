"""Joining, inviting and leaving across servers (both sides of each handshake)."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select

from fast_chat_server.core.hashing import compute_event_id, hash_and_sign_event, sign_event
from fast_chat_server.core.ids import RoomAlias, UserID
from fast_chat_server.core.redaction import redact_event
from fast_chat_server.core.room_versions import KNOWN_ROOM_VERSIONS, RoomVersion, get_room_version
from fast_chat_server.core.signing import SignatureError
from fast_chat_server.core.state_res import auth_chain
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.federation.client import FederationError, q
from fast_chat_server.federation.inbound import PduError
from fast_chat_server.services.events import load_event_json, pdu_without_id
from fast_chat_server.services.notifier import request_wake
from fast_chat_server.services.serialize import strip_state
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import CurrentStateEvent, Room

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

# Room versions we can take part in over federation (v1/v2 use another event ID format).
FEDERATION_ROOM_VERSIONS = sorted(
    (v for v in KNOWN_ROOM_VERSIONS if v.isdigit() and int(v) >= 3), key=int
)
INVITE_STATE_TYPES = (
    "m.room.create",
    "m.room.name",
    "m.room.avatar",
    "m.room.topic",
    "m.room.join_rules",
    "m.room.canonical_alias",
    "m.room.encryption",
)


class MembershipHandler:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    @property
    def local(self) -> str:
        return self.server.settings.server_name

    @property
    def _client(self) -> Any:
        return self.server.federation.client

    @property
    def _inbound(self) -> Any:
        return self.server.federation.inbound

    async def local_users_joined(self, session: Any, room_id: str) -> bool:
        rows = await session.execute(
            select(CurrentStateEvent.state_key).where(
                CurrentStateEvent.room_id == room_id,
                CurrentStateEvent.type == "m.room.member",
                CurrentStateEvent.membership == "join",
                CurrentStateEvent.state_key.endswith(f":{self.local}"),
            )
        )
        return rows.first() is not None

    # --- this server joins / leaves a remote room --------------------------------------------

    async def resolve_remote_alias(self, alias: str) -> tuple[str, list[str]]:
        server_name = RoomAlias.parse(alias).server_name
        try:
            body = await self._client.get_json(
                server_name, "/_matrix/federation/v1/query/directory", query={"room_alias": alias}
            )
        except FederationError as exc:
            raise MatrixError(404, ErrCode.NOT_FOUND, f"Room alias {alias} not found") from exc
        room_id = body.get("room_id") if isinstance(body, dict) else None
        if not isinstance(room_id, str):
            raise MatrixError(502, ErrCode.UNKNOWN, f"{server_name} gave no room for {alias}")
        servers = body.get("servers")
        if not isinstance(servers, list) or not all(isinstance(s, str) for s in servers):
            servers = []
        return room_id, servers or [server_name]

    async def _membership_template(
        self, destination: str, kind: str, room_id: str, user_id: str
    ) -> tuple[dict[str, Any], RoomVersion]:
        query = {"ver": FEDERATION_ROOM_VERSIONS} if kind == "join" else None
        body = await self._client.get_json(
            destination,
            f"/_matrix/federation/v1/make_{kind}/{q(room_id)}/{q(user_id)}",
            query=query,
        )
        version_id = str(body.get("room_version") or "1")
        if version_id not in FEDERATION_ROOM_VERSIONS:
            raise MatrixError(
                400,
                ErrCode.INCOMPATIBLE_ROOM_VERSION,
                f"Room version {version_id} is not supported",
                room_version=version_id,
            )
        template = body.get("event")
        if (
            not isinstance(template, dict)
            or template.get("room_id") != room_id
            or template.get("sender") != user_id
            or template.get("state_key") != user_id
            or template.get("type") != "m.room.member"
            or (template.get("content") or {}).get("membership") != kind
        ):
            raise FederationError(destination, f"bad make_{kind} template")
        return template, get_room_version(version_id)

    async def _sign_template(
        self, template: dict[str, Any], version: RoomVersion, content: dict[str, Any]
    ) -> dict[str, Any]:
        event = {
            k: v
            for k, v in template.items()
            if k not in ("signatures", "hashes", "unsigned", "event_id", "origin")
        }
        event["content"] = {**event.get("content", {}), **content}
        event["origin_server_ts"] = now_ms()
        signed = hash_and_sign_event(event, self.local, self.server.signing_key, version)
        signed["event_id"] = compute_event_id(signed, version)
        return signed

    async def join_remote(self, user_id: str, room_id: str, servers: Iterable[str]) -> str:
        candidates = [s for s in dict.fromkeys(servers) if s and s != self.local]
        if not candidates:
            raise MatrixError(404, ErrCode.NOT_FOUND, "No server to join this room through")
        async with self.server.db.read() as session:
            profile = await self.server.rooms.profile(session, user_id)
        last_error: Exception | None = None
        for destination in candidates:
            try:
                template, version = await self._membership_template(
                    destination, "join", room_id, user_id
                )
                event = await self._sign_template(template, version, profile)
                body = await self._client.put_json(
                    destination,
                    f"/_matrix/federation/v2/send_join/{q(room_id)}/{q(event['event_id'])}",
                    pdu_without_id(event),
                )
                await self._complete_join(destination, event, version, body)
                return room_id
            except (FederationError, PduError, SignatureError) as exc:
                logger.info("joining %s via %s failed: %s", room_id, destination, exc)
                last_error = exc
        if isinstance(last_error, FederationError) and last_error.status == 403:
            raise MatrixError(403, ErrCode.FORBIDDEN, "You are not allowed to join this room")
        raise MatrixError(502, ErrCode.UNKNOWN, f"Could not join the room: {last_error}")

    async def _complete_join(
        self, origin: str, join: dict[str, Any], version: RoomVersion, body: dict[str, Any]
    ) -> None:
        returned = body.get("event")
        if isinstance(returned, dict):  # the resident server may have added its signature
            checked = await self._inbound.verified(returned, version)
            if checked["event_id"] == join["event_id"]:
                join = checked
        state = [await self._inbound.verified(p, version) for p in body.get("state") or []]
        chain = [await self._inbound.verified(p, version) for p in body.get("auth_chain") or []]
        room_id = join["room_id"]
        create = next((e for e in state if e["type"] == "m.room.create"), None)
        if create is None or create["room_id"] != room_id:
            raise PduError("send_join state has no create event")
        async with self.server.transaction() as session:
            room = await session.get(Room, room_id)
            if room is None:
                session.add(
                    Room(
                        room_id=room_id,
                        room_version=version.identifier,
                        creator=create.get("sender"),
                        created_ts=now_ms(),
                    )
                )
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
        assert room is not None
        await self._inbound.store_outliers(room, [*chain, *state], origin)
        before = {(e["type"], e["state_key"]): e["event_id"] for e in state if "state_key" in e}
        async with self.server.transaction() as session:
            db_room = await self.server.events.get_room(session, room_id, lock=True)
            reason = await self._inbound._auth_reason(session, join, version, before)
            if reason is not None:
                raise PduError(f"our join was rejected: {reason}")
            await self.server.events.persist_federated(
                session, join, db_room, version, state_before=before
            )

    async def leave_remote(self, user_id: str, room_id: str, servers: Iterable[str]) -> None:
        """Reject an invite (or leave a room we have no state for) via other servers."""
        last_error: Exception | None = None
        for destination in [s for s in dict.fromkeys(servers) if s and s != self.local]:
            try:
                template, version = await self._membership_template(
                    destination, "leave", room_id, user_id
                )
                event = await self._sign_template(template, version, {})
                await self._client.put_json(
                    destination,
                    f"/_matrix/federation/v2/send_leave/{q(room_id)}/{q(event['event_id'])}",
                    pdu_without_id(event),
                )
            except (FederationError, MatrixError) as exc:
                last_error = exc
                continue
            await self._store_local_membership(room_id, version, event)
            return
        logger.info("remote leave of %s failed (%s); forgetting the invite", room_id, last_error)
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
        if room is not None:
            # Couldn't reach anyone: drop the invite locally so the user isn't stuck with it.
            version = get_room_version(room.room_version)
            async with self.server.transaction() as session:
                await session.execute(
                    delete(CurrentStateEvent).where(
                        CurrentStateEvent.room_id == room_id,
                        CurrentStateEvent.type == "m.room.member",
                        CurrentStateEvent.state_key == user_id,
                    )
                )
                db_room = await self.server.events.get_room(session, room_id)
                db_room.current_state_group = None
                request_wake(session)
            del version

    async def _store_local_membership(
        self, room_id: str, version: RoomVersion, event: dict[str, Any]
    ) -> None:
        """Record a membership event for a room we have no state for (invites, rejections)."""
        async with self.server.transaction() as session:
            room = await session.get(Room, room_id)
            if room is None:
                room = Room(
                    room_id=room_id,
                    room_version=version.identifier,
                    creator=None,
                    created_ts=now_ms(),
                )
                session.add(room)
                await session.flush()
            await self.server.events.persist_federated(
                session, event, room, version, state_before=None
            )
            current = await self.server.state.load(
                session, await self.server.state.current_group(session, room)
            )
            current[("m.room.member", event["state_key"])] = event["event_id"]
            await self.server.events.set_current_state(session, room, current)
            request_wake(session)

    # --- invites -------------------------------------------------------------------------

    async def invite_remote(
        self, event: dict[str, Any], version: RoomVersion, state: dict[Any, dict[str, Any]]
    ) -> dict[str, Any]:
        """``cosign`` hook: have the invitee's server sign our invite event."""
        destination = UserID.parse(event["state_key"]).server_name
        stripped = [strip_state(e) for (t, _), e in state.items() if t in INVITE_STATE_TYPES]
        sender_member = state.get(("m.room.member", event["sender"]))
        if sender_member:
            stripped.append(strip_state(sender_member))
        try:
            body = await self._client.put_json(
                destination,
                f"/_matrix/federation/v2/invite/{q(event['room_id'])}/{q(event['event_id'])}",
                {
                    "event": pdu_without_id(event),
                    "room_version": version.identifier,
                    "invite_room_state": stripped,
                },
            )
        except FederationError as exc:
            if exc.status == 403:
                raise MatrixError(
                    403, ErrCode.FORBIDDEN, "The other server refused the invite"
                ) from exc
            raise MatrixError(502, ErrCode.UNKNOWN, f"Could not invite: {exc}") from exc
        signed = await self._inbound.verified(body["event"], version)
        if signed["event_id"] != event["event_id"]:
            raise MatrixError(502, ErrCode.UNKNOWN, "The other server changed the invite")
        try:  # the invitee's server must have signed it too
            await self.server.federation.keyring.verify_json(
                redact_event(pdu_without_id(signed), version), destination
            )
        except SignatureError as exc:
            raise MatrixError(502, ErrCode.UNKNOWN, f"Invite not signed by {destination}") from exc
        return dict(signed)

    async def on_invite(
        self, origin: str, body: dict[str, Any], room_id: str, event_id: str
    ) -> dict[str, Any]:
        """``PUT /v2/invite``: a user on this server is invited to a room elsewhere."""
        version_id = str(body.get("room_version") or "1")
        if version_id not in FEDERATION_ROOM_VERSIONS:
            raise MatrixError(
                400,
                ErrCode.INCOMPATIBLE_ROOM_VERSION,
                f"Room version {version_id} is not supported",
                room_version=version_id,
            )
        async with self.server.db.read() as session:
            await self.server.rooms.ensure_not_blocked(session, room_id)
        version = get_room_version(version_id)
        try:
            event = await self._inbound.verified(body.get("event"), version)
        except (PduError, SignatureError) as exc:
            raise MatrixError(400, ErrCode.BAD_JSON, f"Invalid invite: {exc}") from None
        target = event.get("state_key")
        if (
            event["event_id"] != event_id
            or event["room_id"] != room_id
            or event["type"] != "m.room.member"
            or (event["content"] or {}).get("membership") != "invite"
            or not isinstance(target, str)
            or UserID.parse(event["sender"]).server_name != origin
            or UserID.parse(target).server_name != self.local
        ):
            raise MatrixError(400, ErrCode.INVALID_PARAM, "Not a valid invite for this server")
        from fast_chat_server.storage.models import User

        async with self.server.db.read() as session:
            if await session.get(User, target) is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown user")
            joined = await self.local_users_joined(session, room_id)
        signed = sign_event(pdu_without_id(event), self.local, self.server.signing_key, version)
        signed["event_id"] = event_id
        if not joined:
            stored = dict(signed)
            invite_state = body.get("invite_room_state")
            if isinstance(invite_state, list):
                stored["unsigned"] = {"invite_room_state": invite_state}
            await self._store_local_membership(room_id, version, stored)
        return {"event": pdu_without_id(signed)}

    # --- the resident side of joins and leaves ---------------------------------------------

    async def make_membership(
        self, origin: str, kind: str, room_id: str, user_id: str, versions: list[str]
    ) -> dict[str, Any]:
        if UserID.parse(user_id).server_name != origin:
            raise MatrixError(403, ErrCode.FORBIDDEN, "The user is not on your server")
        async with self.server.transaction() as session:
            room = await session.get(Room, room_id)
            if room is None or not await self.local_users_joined(session, room_id):
                raise MatrixError(404, ErrCode.NOT_FOUND, "This server is not in the room")
            if kind != "leave":
                await self.server.rooms.ensure_not_blocked(session, room_id)
            if kind == "join" and room.room_version not in versions:
                raise MatrixError(
                    400,
                    ErrCode.INCOMPATIBLE_ROOM_VERSION,
                    "Your server does not support this room version",
                    room_version=room.room_version,
                )
            content: dict[str, Any] = {"membership": kind}
            if kind == "join":
                state = await self.server.events.current_state(session, room_id)
                rules = state.get(("m.room.join_rules", ""), {}).get("content", {})
                current = state.get(("m.room.member", user_id))
                invited = current is not None and current["content"].get("membership") == "invite"
                if rules.get("join_rule") in ("restricted", "knock_restricted") and not invited:
                    via = await self.server.rooms._restricted_join_authoriser(
                        session, room.room_version, state, rules, user_id
                    )
                    if via is not None:
                        content["join_authorised_via_users_server"] = via
            event, _, _, _ = await self.server.events.prepare_event(
                session,
                room_id=room_id,
                sender=user_id,
                event_type="m.room.member",
                state_key=user_id,
                content=content,
            )
            version_id = room.room_version
            await session.rollback()  # templates change nothing
        return {"event": dict(event), "room_version": version_id}

    async def send_membership(
        self, origin: str, kind: str, room_id: str, event_id: str, pdu: Any
    ) -> dict[str, Any]:
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
            if room is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown room")
            if kind != "leave":
                # The same checks as make_join/make_knock: a server that skips those
                # and builds the event itself must not get in either.
                await self.server.rooms.ensure_not_blocked(session, room_id)
                if not await self.local_users_joined(session, room_id):
                    raise MatrixError(404, ErrCode.NOT_FOUND, "This server is not in the room")
        version = get_room_version(room.room_version)
        try:
            event = await self._inbound.verified(pdu, version)
        except (PduError, SignatureError) as exc:
            raise MatrixError(400, ErrCode.BAD_JSON, f"Invalid event: {exc}") from None
        if (
            event["event_id"] != event_id
            or event["room_id"] != room_id
            or event["type"] != "m.room.member"
            or event.get("state_key") != event["sender"]
            or (event["content"] or {}).get("membership") != kind
            or UserID.parse(event["sender"]).server_name != origin
        ):
            raise MatrixError(400, ErrCode.INVALID_PARAM, f"Not a valid {kind} event")
        via = (event["content"] or {}).get("join_authorised_via_users_server")
        if kind == "join" and isinstance(via, str) and UserID.parse(via).server_name == self.local:
            event = {
                **sign_event(pdu_without_id(event), self.local, self.server.signing_key, version),
                "event_id": event_id,
            }
        try:
            await self._inbound.handle_pdu(origin, event, version)
        except PduError as exc:
            raise MatrixError(403, ErrCode.FORBIDDEN, str(exc)) from None
        if kind != "join":
            return {}
        async with self.server.db.read() as session:
            before = await self.server.state.before(session, event_id) or {}
            events, _ = await self.server.state.event_map(session, before.values())
        state_ids = set(before.values())
        chain_ids = auth_chain([*state_ids], events) | set(event["auth_events"])
        chain_ids -= state_ids
        async with self.server.db.read() as session:
            rows = await self.server.events.get_events(session, chain_ids | state_ids)

        def pdus(ids: set[str]) -> list[dict[str, Any]]:
            return [
                pdu_without_id(load_event_json(rows[i].json, i)) for i in sorted(ids) if i in rows
            ]

        return {
            "origin": self.local,
            "event": pdu_without_id(event),
            "state": pdus(state_ids),
            "auth_chain": pdus(chain_ids),
            "members_omitted": False,
        }
