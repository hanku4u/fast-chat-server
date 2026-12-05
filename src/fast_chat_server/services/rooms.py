"""Room creation, membership changes, aliases and profile propagation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.core.auth_rules import (
    get_named_level,
    get_send_level,
    get_user_power_level,
)
from fast_chat_server.core.ids import InvalidIdError, RoomAlias, RoomID, UserID
from fast_chat_server.core.room_versions import CREATABLE_ROOM_VERSIONS, get_room_version
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.events import TxnKey
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import (
    BlockedRoom,
    CurrentStateEvent,
    ForgottenRoom,
    Room,
    User,
)
from fast_chat_server.storage.models import RoomAlias as RoomAliasRow

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer
    from fast_chat_server.services.auth import Requester

PRESETS = {
    "private_chat": {"join_rule": "invite", "history_visibility": "shared", "guest": "can_join"},
    "trusted_private_chat": {
        "join_rule": "invite",
        "history_visibility": "shared",
        "guest": "can_join",
    },
    "public_chat": {"join_rule": "public", "history_visibility": "shared", "guest": "forbidden"},
}


def default_power_levels(creator: str, preset: str, invitees: list[str]) -> dict[str, Any]:
    users = {creator: 100}
    if preset == "trusted_private_chat":
        users.update({u: 100 for u in invitees})
    return {
        "users": users,
        "users_default": 0,
        "events": {
            "m.room.name": 50,
            "m.room.avatar": 50,
            "m.room.topic": 50,
            "m.room.canonical_alias": 50,
            "m.room.power_levels": 100,
            "m.room.history_visibility": 100,
            "m.room.tombstone": 100,
            "m.room.server_acl": 100,
            "m.room.encryption": 100,
        },
        "events_default": 0,
        "state_default": 50,
        "ban": 50,
        "kick": 50,
        "redact": 50,
        "invite": 50 if preset == "public_chat" else 0,
        "notifications": {"room": 50},
    }


class RoomService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    @property
    def events(self) -> Any:
        return self.server.events

    # --- profile ----------------------------------------------------------------------

    async def profile(self, session: AsyncSession, user_id: str) -> dict[str, Any]:
        user = await session.get(User, user_id)
        if user is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "User not found")
        profile: dict[str, Any] = {}
        if user.display_name is not None:
            profile["displayname"] = user.display_name
        if user.avatar_url is not None:
            profile["avatar_url"] = user.avatar_url
        return profile

    async def set_profile(self, user_id: str, field: str, value: str | None) -> None:
        async with self.server.transaction() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "User not found")
            if field == "displayname":
                user.display_name = value
            else:
                user.avatar_url = value
            await session.flush()
            profile = await self.profile(session, user_id)
            rooms = await self.joined_rooms(session, user_id)
            for room_id in rooms:
                await self.events.create_event(
                    session,
                    room_id=room_id,
                    sender=user_id,
                    event_type="m.room.member",
                    state_key=user_id,
                    content={"membership": "join", **profile},
                )

    # --- queries ----------------------------------------------------------------------

    async def joined_rooms(self, session: AsyncSession, user_id: str) -> list[str]:
        rows = await session.execute(
            select(CurrentStateEvent.room_id).where(
                CurrentStateEvent.type == "m.room.member",
                CurrentStateEvent.state_key == user_id,
                CurrentStateEvent.membership == "join",
            )
        )
        return sorted(rows.scalars())

    async def require_membership(
        self,
        session: AsyncSession,
        room_id: str,
        user_id: str,
        allowed: tuple[str, ...] = ("join",),
    ) -> None:
        membership = await self.events.membership(session, room_id, user_id)
        if membership not in allowed:
            raise MatrixError(403, ErrCode.FORBIDDEN, f"{user_id} is not in room {room_id}")

    async def forget(self, session: AsyncSession, room_id: str, user_id: str) -> None:
        """Forget a room the user has left: no more history, no more /sync entries."""
        row = (
            await session.execute(
                select(CurrentStateEvent.membership, CurrentStateEvent.event_id).where(
                    CurrentStateEvent.room_id == room_id,
                    CurrentStateEvent.type == "m.room.member",
                    CurrentStateEvent.state_key == user_id,
                )
            )
        ).one_or_none()
        if row is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "You have never been in this room")
        membership, event_id = row
        if membership not in ("leave", "ban"):
            raise MatrixError(400, ErrCode.UNKNOWN, "Leave the room before forgetting it")
        existing = await session.get(ForgottenRoom, (user_id, room_id))
        if existing is None:
            existing = ForgottenRoom(user_id=user_id, room_id=room_id)
            session.add(existing)
        existing.membership_event_id = event_id
        existing.forgotten_ts = now_ms()

    async def set_directory_visibility(
        self, session: AsyncSession, room_id: str, requester: Requester, public: bool
    ) -> None:
        """List a room in the public directory, or remove it.

        Server admins may always; otherwise the requester must be joined, with the
        power level to set the room's address (m.room.canonical_alias), as in Synapse.
        """
        room = await self.events.get_room(session, room_id)
        if not requester.is_admin:
            await self.require_membership(session, room_id, requester.user_id)
            state = await self.events.current_state(session, room_id)
            version = get_room_version(room.room_version)
            needed = get_send_level(state, "m.room.canonical_alias", True, version)
            if get_user_power_level(state, requester.user_id, version) < needed:
                raise MatrixError(
                    403,
                    ErrCode.FORBIDDEN,
                    "You need permission to set the room's address to change its directory listing",
                )
        room.is_public = public

    # --- aliases ----------------------------------------------------------------------

    async def resolve_alias(self, session: AsyncSession, alias: str) -> str:
        room_id, _servers = await self.resolve_alias_servers(session, alias)
        return room_id

    async def resolve_alias_servers(
        self, session: AsyncSession, alias: str
    ) -> tuple[str, list[str]]:
        """The room an alias points to, and servers to join it through.

        For a remote alias, the servers its own server named. For ours, this
        server first, then the other servers with users in the room.
        """
        try:
            parsed = RoomAlias.parse(alias)
        except InvalidIdError as exc:
            raise MatrixError(400, ErrCode.INVALID_PARAM, str(exc)) from None
        if parsed.server_name != self.server.settings.server_name:
            if not self.server.federation.enabled:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Federation is disabled")
            remote_id, servers = await self.server.federation.membership.resolve_remote_alias(alias)
            return str(remote_id), servers
        room_id = (
            await session.execute(
                select(RoomAliasRow.room_id).where(RoomAliasRow.room_alias == alias)
            )
        ).scalar_one_or_none()
        if room_id is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Room alias not found")
        others = await self.server.federation.outbound.servers_in_room(session, room_id)
        return room_id, [self.server.settings.server_name, *sorted(others)]

    async def create_alias(
        self, session: AsyncSession, alias: str, room_id: str, creator: str
    ) -> None:
        try:
            parsed = RoomAlias.parse(alias)
        except InvalidIdError as exc:
            raise MatrixError(400, ErrCode.INVALID_PARAM, str(exc)) from None
        if parsed.server_name != self.server.settings.server_name:
            raise MatrixError(400, ErrCode.INVALID_PARAM, "Alias must be on this server")
        if await session.get(RoomAliasRow, alias) is not None:
            raise MatrixError(409, ErrCode.ROOM_IN_USE, "Room alias already taken")
        await self.events.get_room(session, room_id)
        session.add(RoomAliasRow(room_alias=alias, room_id=room_id, creator=creator))
        await session.flush()

    async def delete_alias(
        self, session: AsyncSession, alias: str, requester: str, is_admin: bool
    ) -> None:
        row = await session.get(RoomAliasRow, alias)
        if row is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Room alias not found")
        if row.creator != requester and not is_admin:
            state = await self.events.current_state(session, row.room_id)
            version = get_room_version(
                (await self.events.get_room(session, row.room_id)).room_version
            )
            if get_user_power_level(state, requester, version) < 50:
                raise MatrixError(403, ErrCode.FORBIDDEN, "Not allowed to delete this alias")
        await session.execute(delete(RoomAliasRow).where(RoomAliasRow.room_alias == alias))

    # --- creation ---------------------------------------------------------------------

    async def create_room(self, creator: str, body: dict[str, Any]) -> str:
        settings = self.server.settings
        version_id = str(body.get("room_version") or settings.default_room_version)
        if version_id not in CREATABLE_ROOM_VERSIONS:
            raise MatrixError(
                400, ErrCode.UNSUPPORTED_ROOM_VERSION, f"Unsupported room version {version_id}"
            )
        version = get_room_version(version_id)
        visibility = body.get("visibility", "private")
        preset = body.get("preset") or ("public_chat" if visibility == "public" else "private_chat")
        if preset not in PRESETS:
            raise MatrixError(400, ErrCode.INVALID_PARAM, f"Unknown preset {preset}")
        invitees = [str(u) for u in body.get("invite", []) or []]
        for invitee in invitees:
            try:
                UserID.parse(invitee)
            except InvalidIdError as exc:
                raise MatrixError(400, ErrCode.INVALID_PARAM, str(exc)) from None
        if body.get("invite_3pid"):
            raise MatrixError(400, ErrCode.UNRECOGNIZED, "3PID invites are not supported")
        initial_state = body.get("initial_state") or []
        if not isinstance(initial_state, list) or not all(
            isinstance(item, dict)
            and isinstance(item.get("type"), str)
            and isinstance(item.get("content", {}), dict)
            and isinstance(item.get("state_key", ""), str)
            for item in initial_state
        ):
            raise MatrixError(
                400,
                ErrCode.BAD_JSON,
                "initial_state must be a list of {type, state_key, content} objects",
            )

        room_id = str(RoomID.generate(settings.server_name))
        alias = None
        if body.get("room_alias_name"):
            alias = f"#{body['room_alias_name']}:{settings.server_name}"

        async with self.server.transaction() as session:
            session.add(
                Room(
                    room_id=room_id,
                    room_version=version_id,
                    creator=creator,
                    created_ts=now_ms(),
                    is_public=visibility == "public",
                )
            )
            await session.flush()

            creation = dict(body.get("creation_content") or {})
            creation["room_version"] = version_id
            if not version.implicit_room_creator:
                creation["creator"] = creator
            create = {
                "room_id": room_id,
                "sender": creator,
                "type": "m.room.create",
                "state_key": "",
                "content": creation,
                "origin_server_ts": now_ms(),
                "depth": 1,
                "prev_events": [],
                "auth_events": [],
            }
            await self.events.create_room_event(session, room_id, version, create)

            async def send(event_type: str, content: dict[str, Any], state_key: str = "") -> None:
                await self.events.create_event(
                    session,
                    room_id=room_id,
                    sender=creator,
                    event_type=event_type,
                    content=content,
                    state_key=state_key,
                )

            profile = await self.profile(session, creator)
            await send("m.room.member", {"membership": "join", **profile}, creator)
            power = default_power_levels(creator, preset, invitees)
            power.update(body.get("power_level_content_override") or {})
            await send("m.room.power_levels", power)
            if alias:
                await self.create_alias(session, alias, room_id, creator)
                await send("m.room.canonical_alias", {"alias": alias})
            preset_values = PRESETS[preset]
            await send("m.room.join_rules", {"join_rule": preset_values["join_rule"]})
            await send(
                "m.room.history_visibility",
                {"history_visibility": preset_values["history_visibility"]},
            )
            await send("m.room.guest_access", {"guest_access": preset_values["guest"]})
            for item in initial_state:
                await send(
                    str(item["type"]), dict(item.get("content", {})), str(item.get("state_key", ""))
                )
            if body.get("name"):
                await send("m.room.name", {"name": str(body["name"])})
            if body.get("topic"):
                await send("m.room.topic", {"topic": str(body["topic"])})
            for invitee in invitees:
                content: dict[str, Any] = {"membership": "invite"}
                if body.get("is_direct"):
                    content["is_direct"] = True
                await self._send_membership(session, creator, room_id, invitee, content)
        return room_id

    # --- membership -------------------------------------------------------------------

    async def _send_membership(
        self,
        session: AsyncSession,
        sender: str,
        room_id: str,
        target: str,
        content: dict[str, Any],
        txn: TxnKey | None = None,
    ) -> dict[str, Any]:
        target_server = UserID.parse(target).server_name
        remote = target_server != self.server.settings.server_name
        if remote and not self.server.federation.enabled:
            raise MatrixError(403, ErrCode.FORBIDDEN, "Federation is disabled on this server")
        if remote and content["membership"] == "invite":
            if not self.server.settings.federation.allows(target_server):
                raise MatrixError(
                    403, ErrCode.FORBIDDEN, f"Federation with {target_server} is not allowed"
                )
            room = await self.events.get_room(session, room_id)
            version = get_room_version(room.room_version)
            invited: dict[str, Any] = await self.events.create_event(
                session,
                room_id=room_id,
                sender=sender,
                event_type="m.room.member",
                state_key=target,
                content=content,
                txn=txn,
                cosign=lambda event, state: self.server.federation.membership.invite_remote(
                    event, version, state
                ),
            )
            return invited
        if content["membership"] in ("invite", "join") and not remote:
            exists = await session.get(User, target)
            if exists is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, f"Unknown user {target}")
        event: dict[str, Any] = await self.events.create_event(
            session,
            room_id=room_id,
            sender=sender,
            event_type="m.room.member",
            state_key=target,
            content=content,
            txn=txn,
        )
        return event

    async def _remote_join_servers(
        self, user_id: str, room_id: str, servers: list[str]
    ) -> list[str] | None:
        """Servers to join through if this server isn't in the room, else None."""
        local = self.server.settings.server_name
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
            if room is not None and await self.server.federation.membership.local_users_joined(
                session, room_id
            ):
                return None
            invite = None
            if room is not None:
                invite = (await self.events.current_state(session, room_id)).get(
                    ("m.room.member", user_id)
                )
        candidates = list(servers)
        if invite is not None and invite["content"].get("membership") == "invite":
            candidates.append(UserID.parse(invite["sender"]).server_name)
        candidates.append(RoomID.parse(room_id).server_name)
        remote = [s for s in dict.fromkeys(candidates) if s != local]
        if not remote or not self.server.federation.enabled:
            return None if room is not None else []
        return remote

    async def ensure_not_blocked(self, session: AsyncSession, room_id: str) -> None:
        if await session.get(BlockedRoom, room_id) is not None:
            raise MatrixError(
                403, ErrCode.FORBIDDEN, "This room has been blocked by a server administrator"
            )

    async def join(
        self, user_id: str, room_id_or_alias: str, servers: list[str] | None = None
    ) -> str:
        servers = list(servers or [])
        room_id = room_id_or_alias
        if room_id_or_alias.startswith("#"):
            try:
                alias = RoomAlias.parse(room_id_or_alias)
            except InvalidIdError as exc:
                raise MatrixError(400, ErrCode.INVALID_PARAM, str(exc)) from None
            if (
                alias.server_name != self.server.settings.server_name
                and self.server.federation.enabled
            ):
                (
                    room_id,
                    alias_servers,
                ) = await self.server.federation.membership.resolve_remote_alias(room_id_or_alias)
                servers += alias_servers
        else:
            try:
                RoomID.parse(room_id)
            except InvalidIdError as exc:
                raise MatrixError(400, ErrCode.INVALID_PARAM, str(exc)) from None
        if not room_id.startswith("#"):
            async with self.server.db.read() as session:
                await self.ensure_not_blocked(session, room_id)
            remote = await self._remote_join_servers(user_id, room_id, servers)
            if remote == []:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Room not found")
            if remote:
                return await self.server.federation.membership.join_remote(user_id, room_id, remote)
        async with self.server.transaction() as session:
            if room_id.startswith("#"):
                room_id = await self.resolve_alias(session, room_id)
            await self.ensure_not_blocked(session, room_id)
            room = await self.events.get_room(session, room_id)
            state = await self.events.current_state(session, room_id)
            current = state.get(("m.room.member", user_id))
            if current and current["content"].get("membership") == "join":
                return room_id
            content: dict[str, Any] = {"membership": "join", **await self.profile(session, user_id)}
            rules = state.get(("m.room.join_rules", ""), {}).get("content", {})
            if rules.get("join_rule") in ("restricted", "knock_restricted") and not (
                current and current["content"].get("membership") == "invite"
            ):
                via = await self._restricted_join_authoriser(
                    session, room.room_version, state, rules, user_id
                )
                if via is not None:
                    content["join_authorised_via_users_server"] = via
            await self.events.create_event(
                session,
                room_id=room_id,
                sender=user_id,
                event_type="m.room.member",
                state_key=user_id,
                content=content,
            )
        return room_id

    async def _restricted_join_authoriser(
        self,
        session: AsyncSession,
        version_id: str,
        state: dict[tuple[str, str], Any],
        rules: dict[str, Any],
        user_id: str,
    ) -> str | None:
        allowed_rooms = [
            entry.get("room_id")
            for entry in rules.get("allow", []) or []
            if isinstance(entry, dict) and entry.get("type") == "m.room_membership"
        ]
        joined = set(await self.joined_rooms(session, user_id))
        if not any(r in joined for r in allowed_rooms):
            return None
        version = get_room_version(version_id)
        invite_level = get_named_level(state, "invite", version)
        for (event_type, key), event in state.items():
            if (
                event_type == "m.room.member"
                and event["content"].get("membership") == "join"
                and UserID.parse(key).server_name == self.server.settings.server_name
                and get_user_power_level(state, key, version) >= invite_level
            ):
                return key
        return None

    async def change_membership(
        self,
        sender: str,
        room_id: str,
        target: str,
        membership: str,
        reason: str | None = None,
        is_direct: bool = False,
    ) -> None:
        if membership == "leave" and sender == target and self.server.federation.enabled:
            servers = await self._remote_join_servers(sender, room_id, [])
            if servers:  # an invite to a room this server isn't in: reject it remotely
                await self.server.federation.membership.leave_remote(sender, room_id, servers)
                return
        if membership in ("invite", "join", "knock"):
            async with self.server.db.read() as session:
                await self.ensure_not_blocked(session, room_id)
        async with self.server.transaction() as session:
            content: dict[str, Any] = {"membership": membership}
            if reason:
                content["reason"] = reason
            if is_direct:
                content["is_direct"] = True
            if membership == "invite":
                await self.events.get_room(session, room_id)
            await self._send_membership(session, sender, room_id, target, content)
