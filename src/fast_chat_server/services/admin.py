"""Server administration (``/_fcs/admin/v1``): users, rooms, media, federation.

Admins are users in one of ``auth.gitlab.admin_groups`` when they last signed
in; the flag can't be changed here, only in GitLab. Every change made through
this service is recorded in ``admin_audit``.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, cast, delete, func, or_, select, type_coerce

from fast_chat_server import __version__
from fast_chat_server.core.ids import UserID
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services import passwords
from fast_chat_server.services.events import MAIN_STREAM, load_event_json
from fast_chat_server.services.remote_media import DAY_MS, remote_key
from fast_chat_server.services.util import LIKE_ESCAPE, contains_pattern, now_ms
from fast_chat_server.storage.models import (
    AccessToken,
    AdminAuditEntry,
    BlockedRoom,
    CurrentStateEvent,
    Device,
    Event,
    FederationDestination,
    Media,
    RemoteMedia,
    Room,
    RoomAlias,
    User,
    UserConnection,
    UserExternalId,
    UserLlmProvider,
)
from fast_chat_server.storage.streams import current_stream_position

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

MAX_PAGE = 500
# Memberships that make a local user part of a room (shut down: they all leave).
_PRESENT = ("join", "invite", "knock")


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, MAX_PAGE)), max(0, offset)


def _paged(items: list[dict[str, Any]], limit: int, offset: int, key: str) -> dict[str, Any]:
    out: dict[str, Any] = {key: items[:limit]}
    if len(items) > limit:
        out["next_from"] = offset + limit
    return out


class AdminService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    @property
    def _local(self) -> str:
        return self.server.settings.server_name

    async def _audit(
        self, session: AsyncSession, admin: str, action: str, target: str, **detail: Any
    ) -> None:
        session.add(
            AdminAuditEntry(
                ts=now_ms(), admin=admin, action=action, target=target, detail=json.dumps(detail)
            )
        )
        logger.info("admin %s: %s %s %s", admin, action, target, detail or "")

    # --- server ------------------------------------------------------------------------

    async def server_info(self) -> dict[str, Any]:
        async with self.server.db.read() as session:

            async def count(query: Any) -> int:
                return int((await session.execute(query)).scalar_one())

            users = await count(select(func.count()).select_from(User))
            active = await count(
                select(func.count()).select_from(User).where(User.is_deactivated.is_(False))
            )
            rooms = await count(select(func.count()).select_from(Room))
            events = await count(select(func.count()).select_from(Event))
            media_count, media_bytes = (
                await session.execute(select(func.count(), func.coalesce(func.sum(Media.size), 0)))
            ).one()
            remote_count, remote_bytes = (
                await session.execute(
                    select(func.count(), func.coalesce(func.sum(RemoteMedia.size), 0))
                )
            ).one()
            destinations = await count(select(func.count()).select_from(FederationDestination))
            failing = await count(
                select(func.count())
                .select_from(FederationDestination)
                .where(FederationDestination.failures > 0)
            )
            providers = await self.server.llm.configured_count(session)
            connection_counts = await self.server.connections.counts(session)
        settings = self.server.settings
        return {
            "server_name": settings.server_name,
            "version": __version__,
            "database": self.server.db.dialect,
            "bus": "redis" if settings.redis_url else "memory",
            "federation": {
                "mode": settings.federation.mode,
                "destinations": destinations,
                "failing_destinations": failing,
            },
            "users": {"total": users, "active": active},
            "rooms": rooms,
            "events": events,
            "media": {
                "count": int(media_count),
                "bytes": int(media_bytes),
                "backend": settings.media.backend,
                "remote": {
                    "count": int(remote_count),
                    "bytes": int(remote_bytes),
                    "cache_days": settings.media.remote_cache_days,
                },
            },
            "agents": {
                "registered": len(self.server.agent_runtime.agents)
                if self.server.agent_runtime is not None
                else 0,
                "credentials": settings.agents.credentials,
                "own_providers_available": self.server.llm.available,
                "users_with_provider": providers,
                "connections": [
                    {"id": s.id, "name": s.name, "users": connection_counts.get(s.id, 0)}
                    for s in settings.agents.connections
                ],
            },
        }

    async def audit_log(self, limit: int, offset: int, target: str | None) -> dict[str, Any]:
        limit, offset = _page(limit, offset)
        query = select(AdminAuditEntry).order_by(AdminAuditEntry.id.desc())
        if target:
            query = query.where(AdminAuditEntry.target == target)
        async with self.server.db.read() as session:
            rows = (await session.execute(query.offset(offset).limit(limit + 1))).scalars()
            entries = [
                {
                    "ts": r.ts,
                    "admin": r.admin,
                    "action": r.action,
                    "target": r.target,
                    "detail": json.loads(r.detail),
                }
                for r in rows
            ]
        return _paged(entries, limit, offset, "entries")

    # --- users ------------------------------------------------------------------------

    async def _local_user(self, session: AsyncSession, user_id: str) -> User:
        try:
            parsed = UserID.parse(user_id)
        except ValueError:
            raise MatrixError(400, ErrCode.INVALID_PARAM, "Invalid user ID") from None
        user = await session.get(User, user_id) if parsed.server_name == self._local else None
        if user is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "No such user on this server")
        return user

    @staticmethod
    def _user_json(user: User) -> dict[str, Any]:
        return {
            "user_id": user.user_id,
            "display_name": user.display_name,
            "avatar_url": user.avatar_url,
            "user_type": user.user_type,
            "admin": user.is_admin,
            "deactivated": user.is_deactivated,
            "created_ts": user.created_ts,
        }

    async def list_users(
        self, limit: int, offset: int, search: str | None, deactivated: bool | None
    ) -> dict[str, Any]:
        limit, offset = _page(limit, offset)
        query = select(User).order_by(User.user_id)
        if search:
            pattern = contains_pattern(search.lower())
            query = query.where(
                or_(
                    func.lower(User.user_id).like(pattern, escape=LIKE_ESCAPE),
                    func.lower(User.display_name).like(pattern, escape=LIKE_ESCAPE),
                )
            )
        if deactivated is not None:
            query = query.where(User.is_deactivated.is_(deactivated))
        async with self.server.db.read() as session:
            rows = (await session.execute(query.offset(offset).limit(limit + 1))).scalars()
            users = [self._user_json(u) for u in rows]
        return _paged(users, limit, offset, "users")

    async def get_user(self, user_id: str) -> dict[str, Any]:
        async with self.server.db.read() as session:
            user = await self._local_user(session, user_id)
            devices = (
                await session.execute(
                    select(Device).where(Device.user_id == user_id).order_by(Device.device_id)
                )
            ).scalars()
            external = (
                await session.execute(
                    select(UserExternalId).where(UserExternalId.user_id == user_id)
                )
            ).scalars()
            llm = await session.get(UserLlmProvider, user_id)
            connections = (
                await session.execute(
                    select(UserConnection)
                    .where(UserConnection.user_id == user_id)
                    .order_by(UserConnection.service_id)
                )
            ).scalars()
            memberships = await session.execute(
                select(CurrentStateEvent.room_id, CurrentStateEvent.membership).where(
                    CurrentStateEvent.type == "m.room.member",
                    CurrentStateEvent.state_key == user_id,
                    CurrentStateEvent.membership.in_(_PRESENT),
                )
            )
            return {
                **self._user_json(user),
                "devices": [
                    {
                        "device_id": d.device_id,
                        "display_name": d.display_name,
                        "last_seen_ts": d.last_seen_ts,
                        "last_seen_ip": d.last_seen_ip,
                    }
                    for d in devices
                ],
                "external_ids": [{"provider": e.provider, "subject": e.subject} for e in external],
                "has_password": await passwords.stored_hash(session, user_id) is not None,
                "rooms": {room_id: membership for room_id, membership in memberships},
                # The LLM provider they set up for agents, without the key.
                "llm_provider": self.server.llm.describe(llm, hint=False) if llm else None,
                # Their connections to company services, without the tokens.
                "connections": [
                    {
                        **self.server.connections.describe(c, hint=False),
                        "name": self.server.connections.name_of(c.service_id),
                    }
                    for c in connections
                ],
            }

    async def _leave_all(self, user_id: str, reason: str) -> list[str]:
        async with self.server.db.read() as session:
            rooms = list(
                (
                    await session.execute(
                        select(CurrentStateEvent.room_id).where(
                            CurrentStateEvent.type == "m.room.member",
                            CurrentStateEvent.state_key == user_id,
                            CurrentStateEvent.membership.in_(_PRESENT),
                        )
                    )
                ).scalars()
            )
        left = []
        for room_id in rooms:
            try:
                await self.server.rooms.change_membership(
                    user_id, room_id, user_id, "leave", reason=reason
                )
                left.append(room_id)
            except MatrixError as exc:
                logger.warning("could not remove %s from %s: %s", user_id, room_id, exc)
        return left

    async def deactivate_user(
        self, admin: str, user_id: str, *, leave_rooms: bool
    ) -> dict[str, Any]:
        if user_id == admin:
            raise MatrixError(400, ErrCode.INVALID_PARAM, "You can't deactivate yourself")
        async with self.server.transaction() as session:
            user = await self._local_user(session, user_id)
            user.is_deactivated = True
            # Their API key and connection tokens go too: nobody can use them any more.
            await session.execute(delete(UserLlmProvider).where(UserLlmProvider.user_id == user_id))
            await session.execute(delete(UserConnection).where(UserConnection.user_id == user_id))
            await self._audit(session, admin, "deactivate_user", user_id, leave_rooms=leave_rooms)
        await self.server.auth.logout_all(user_id)
        left = await self._leave_all(user_id, "Account deactivated") if leave_rooms else []
        return {"user_id": user_id, "deactivated": True, "left_rooms": left}

    async def create_user(
        self,
        admin: str,
        username: str,
        password: object,
        *,
        display_name: str | None,
        is_admin: bool,
    ) -> dict[str, Any]:
        """A password user (auth.password_login), whatever auth.registration says."""
        if not self.server.settings.auth.password_login:
            raise MatrixError(400, ErrCode.FORBIDDEN, "Password login is disabled")
        user_id = passwords.user_id_for(username, self._local)
        checked = passwords.check_new_password(
            password, self.server.settings.auth.password_min_length
        )
        password_hash = await passwords.hash_password_async(checked)
        async with self.server.transaction() as session:
            await passwords.create_password_user(
                session, user_id, password_hash, display_name=display_name, is_admin=is_admin
            )
            await self._audit(session, admin, "create_user", user_id, admin_user=is_admin)
            user = await self._local_user(session, user_id)
            return self._user_json(user)

    async def set_password(
        self, admin: str, user_id: str, password: object, *, logout_devices: bool
    ) -> dict[str, Any]:
        async with self.server.db.read() as session:
            await self._local_user(session, user_id)
        await self.server.auth.change_password(user_id, password, logout_devices=logout_devices)
        async with self.server.transaction() as session:
            await self._audit(
                session, admin, "set_password", user_id, logout_devices=logout_devices
            )
        return {"user_id": user_id}

    async def set_admin(self, admin: str, user_id: str, is_admin: bool) -> dict[str, Any]:
        if user_id == admin and not is_admin:
            raise MatrixError(400, ErrCode.FORBIDDEN, "You can't remove your own admin rights")
        async with self.server.transaction() as session:
            user = await self._local_user(session, user_id)
            user.is_admin = is_admin
            await self._audit(session, admin, "set_admin", user_id, admin_user=is_admin)
        return {"user_id": user_id, "admin": is_admin}

    async def reactivate_user(self, admin: str, user_id: str) -> dict[str, Any]:
        async with self.server.transaction() as session:
            user = await self._local_user(session, user_id)
            user.is_deactivated = False
            await self._audit(session, admin, "reactivate_user", user_id)
        return {"user_id": user_id, "deactivated": False}

    async def remove_llm_provider(self, admin: str, user_id: str) -> dict[str, Any]:
        """Remove the LLM provider (and API key) a user set up, e.g. after a leak."""
        async with self.server.transaction() as session:
            await self._local_user(session, user_id)
            row = await session.get(UserLlmProvider, user_id)
            if row is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "This user has no LLM provider set up")
            provider = row.provider
            await session.delete(row)
            await self._audit(session, admin, "remove_llm_provider", user_id, provider=provider)
        return {"user_id": user_id, "removed": True}

    async def remove_connection(self, admin: str, user_id: str, service_id: str) -> dict[str, Any]:
        """Remove a user's connection (and token) to a company service."""
        async with self.server.transaction() as session:
            await self._local_user(session, user_id)
            row = await session.get(UserConnection, (user_id, service_id))
            if row is None:
                raise MatrixError(
                    404, ErrCode.NOT_FOUND, f"This user hasn't connected {service_id!r}"
                )
            await session.delete(row)
            await self._audit(session, admin, "remove_connection", user_id, service=service_id)
        return {"user_id": user_id, "service": service_id, "removed": True}

    async def logout_user(self, admin: str, user_id: str) -> dict[str, Any]:
        async with self.server.transaction() as session:
            await self._local_user(session, user_id)
            tokens = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(AccessToken)
                        .where(AccessToken.user_id == user_id)
                    )
                ).scalar_one()
            )
            await self._audit(session, admin, "logout_user", user_id, tokens=tokens)
        await self.server.auth.logout_all(user_id)
        return {"user_id": user_id, "revoked_tokens": tokens}

    # --- rooms ------------------------------------------------------------------------

    async def _room_summaries(
        self, session: AsyncSession, rooms: list[Room]
    ) -> list[dict[str, Any]]:
        ids = [r.room_id for r in rooms]
        if not ids:
            return []
        names: dict[str, dict[str, Any]] = {r: {} for r in ids}
        rows = await session.execute(
            select(CurrentStateEvent.room_id, CurrentStateEvent.type, Event.json, Event.event_id)
            .join(Event, Event.event_id == CurrentStateEvent.event_id)
            .where(
                CurrentStateEvent.room_id.in_(ids),
                CurrentStateEvent.state_key == "",
                CurrentStateEvent.type.in_(("m.room.name", "m.room.canonical_alias")),
            )
        )
        for room_id, event_type, raw, event_id in rows:
            content = load_event_json(raw, event_id).get("content", {})
            if event_type == "m.room.name":
                names[room_id]["name"] = content.get("name")
            else:
                names[room_id]["canonical_alias"] = content.get("alias")
        counts: dict[str, dict[str, int]] = {r: {"joined": 0, "local_joined": 0} for r in ids}
        members = await session.execute(
            select(CurrentStateEvent.room_id, CurrentStateEvent.state_key).where(
                CurrentStateEvent.room_id.in_(ids),
                CurrentStateEvent.type == "m.room.member",
                CurrentStateEvent.membership == "join",
            )
        )
        for room_id, user_id in members:
            counts[room_id]["joined"] += 1
            if UserID.parse(user_id).server_name == self._local:
                counts[room_id]["local_joined"] += 1
        blocked = set(
            (
                await session.execute(
                    select(BlockedRoom.room_id).where(BlockedRoom.room_id.in_(ids))
                )
            ).scalars()
        )
        return [
            {
                "room_id": r.room_id,
                "name": names[r.room_id].get("name"),
                "canonical_alias": names[r.room_id].get("canonical_alias"),
                "creator": r.creator,
                "room_version": r.room_version,
                "created_ts": r.created_ts,
                "public": r.is_public,
                "joined_members": counts[r.room_id]["joined"],
                "joined_local_members": counts[r.room_id]["local_joined"],
                "blocked": r.room_id in blocked,
            }
            for r in rooms
        ]

    async def list_rooms(self, limit: int, offset: int, search: str | None) -> dict[str, Any]:
        limit, offset = _page(limit, offset)
        async with self.server.db.read() as session:
            query = select(Room).order_by(Room.created_ts.desc(), Room.room_id)
            if search:
                # Room IDs, names and aliases (in current state).
                pattern = contains_pattern(search.lower())
                # Events are stored as text: Postgres needs a cast to JSON, while
                # SQLite's JSON functions take the text as it is (and CAST(... AS
                # JSON) there would turn it into a number).
                event_json = (
                    type_coerce(Event.json, JSON)
                    if self.server.db.is_sqlite
                    else cast(Event.json, JSON)
                )

                def state_value(event_type: str, key: str) -> Any:
                    # Only the value itself: the rest of the event JSON would match
                    # common words and every "_" in its keys.
                    return (
                        select(CurrentStateEvent.room_id)
                        .join(Event, Event.event_id == CurrentStateEvent.event_id)
                        .where(
                            CurrentStateEvent.type == event_type,
                            CurrentStateEvent.state_key == "",
                            func.lower(event_json[("content", key)].as_string()).like(
                                pattern, escape=LIKE_ESCAPE
                            ),
                        )
                    )

                named = state_value("m.room.name", "name").union(
                    state_value("m.room.canonical_alias", "alias")
                )
                query = query.where(
                    or_(
                        func.lower(Room.room_id).like(pattern, escape=LIKE_ESCAPE),
                        Room.room_id.in_(named),
                    )
                )
            rooms = list((await session.execute(query.offset(offset).limit(limit + 1))).scalars())
            summaries = await self._room_summaries(session, rooms)
        return _paged(summaries, limit, offset, "rooms")

    async def get_room(self, room_id: str) -> dict[str, Any]:
        async with self.server.db.read() as session:
            room = await session.get(Room, room_id)
            if room is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown room")
            (summary,) = await self._room_summaries(session, [room])
            members = await session.execute(
                select(CurrentStateEvent.state_key, CurrentStateEvent.membership)
                .where(
                    CurrentStateEvent.room_id == room_id,
                    CurrentStateEvent.type == "m.room.member",
                )
                .order_by(CurrentStateEvent.state_key)
            )
            aliases = (
                await session.execute(
                    select(RoomAlias.room_alias).where(RoomAlias.room_id == room_id)
                )
            ).scalars()
            block = await session.get(BlockedRoom, room_id)
            state = await self.server.events.current_state(session, room_id)
        return {
            **summary,
            "members": {user_id: membership for user_id, membership in members},
            "local_aliases": sorted(aliases),
            "block": None
            if block is None
            else {"by": block.blocked_by, "reason": block.reason, "ts": block.blocked_ts},
            "state": sorted(state.values(), key=lambda e: (e["type"], e.get("state_key", ""))),
        }

    async def shutdown_room(self, admin: str, room_id: str, reason: str | None) -> dict[str, Any]:
        """Block the room, remove it from the directory and its aliases, and make
        every local member leave. Other servers' users are not affected."""
        reason = reason or "This room has been shut down by an administrator"
        async with self.server.transaction() as session:
            room = await session.get(Room, room_id)
            if room is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown room")
            room.is_public = False
            aliases = list(
                (
                    await session.execute(
                        select(RoomAlias.room_alias).where(RoomAlias.room_id == room_id)
                    )
                ).scalars()
            )
            await session.execute(delete(RoomAlias).where(RoomAlias.room_id == room_id))
            if await session.get(BlockedRoom, room_id) is None:
                session.add(
                    BlockedRoom(
                        room_id=room_id, blocked_by=admin, reason=reason, blocked_ts=now_ms()
                    )
                )
            members = list(
                (
                    await session.execute(
                        select(CurrentStateEvent.state_key).where(
                            CurrentStateEvent.room_id == room_id,
                            CurrentStateEvent.type == "m.room.member",
                            CurrentStateEvent.membership.in_(_PRESENT),
                        )
                    )
                ).scalars()
            )
            local = [m for m in members if UserID.parse(m).server_name == self._local]
            await self._audit(
                session, admin, "shutdown_room", room_id, reason=reason, removed_aliases=aliases
            )
        removed = []
        for user_id in local:
            try:
                await self.server.rooms.change_membership(
                    user_id, room_id, user_id, "leave", reason=reason
                )
                removed.append(user_id)
            except MatrixError as exc:
                logger.warning("shutdown: could not remove %s from %s: %s", user_id, room_id, exc)
        return {"room_id": room_id, "removed_members": removed, "removed_aliases": aliases}

    async def unblock_room(self, admin: str, room_id: str) -> dict[str, Any]:
        async with self.server.transaction() as session:
            block = await session.get(BlockedRoom, room_id)
            if block is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Room is not blocked")
            await session.delete(block)
            await self._audit(session, admin, "unblock_room", room_id)
        return {"room_id": room_id, "blocked": False}

    # --- media ------------------------------------------------------------------------

    @staticmethod
    def _media_json(media: Media, server_name: str) -> dict[str, Any]:
        return {
            "media_id": media.media_id,
            "mxc": f"mxc://{server_name}/{media.media_id}",
            "content_type": media.content_type,
            "upload_name": media.upload_name,
            "size": media.size,
            "sha256": media.sha256,
            "user_id": media.user_id,
            "created_ts": media.created_ts,
            "quarantined": media.quarantined,
        }

    async def list_media(
        self, limit: int, offset: int, user_id: str | None, quarantined: bool | None
    ) -> dict[str, Any]:
        limit, offset = _page(limit, offset)
        query = select(Media).order_by(Media.created_ts.desc(), Media.media_id)
        if user_id:
            query = query.where(Media.user_id == user_id)
        if quarantined is not None:
            query = query.where(Media.quarantined.is_(quarantined))
        async with self.server.db.read() as session:
            rows = (await session.execute(query.offset(offset).limit(limit + 1))).scalars()
            media = [self._media_json(m, self._local) for m in rows]
        return _paged(media, limit, offset, "media")

    async def set_quarantine(self, admin: str, media_id: str, quarantined: bool) -> dict[str, Any]:
        async with self.server.transaction() as session:
            media = await session.get(Media, media_id)
            if media is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
            media.quarantined = quarantined
            action = "quarantine_media" if quarantined else "unquarantine_media"
            await self._audit(session, admin, action, media_id, uploader=media.user_id)
            return self._media_json(media, self._local)

    async def delete_media(self, admin: str, media_id: str) -> dict[str, Any]:
        async with self.server.transaction() as session:
            media = await session.get(Media, media_id)
            if media is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
            await session.delete(media)
            await self._audit(
                session, admin, "delete_media", media_id, uploader=media.user_id, size=media.size
            )
        await self.server.media.delete_file(media_id)
        return {"media_id": media_id, "deleted": True}

    # --- other servers' media (copies kept here) --------------------------------------

    @staticmethod
    def _remote_json(row: RemoteMedia) -> dict[str, Any]:
        return {
            "origin": row.origin,
            "media_id": row.media_id,
            "mxc": f"mxc://{row.origin}/{row.media_id}",
            "content_type": row.content_type,
            "upload_name": row.upload_name,
            "size": row.size,
            "sha256": row.sha256,
            "fetched_ts": row.fetched_ts,
            "last_access_ts": row.last_access_ts,
            "quarantined": row.quarantined,
        }

    async def list_remote_media(
        self, limit: int, offset: int, origin: str | None, quarantined: bool | None
    ) -> dict[str, Any]:
        limit, offset = _page(limit, offset)
        query = select(RemoteMedia).order_by(
            RemoteMedia.last_access_ts.desc(), RemoteMedia.origin, RemoteMedia.media_id
        )
        if origin:
            query = query.where(RemoteMedia.origin == origin)
        if quarantined is not None:
            query = query.where(RemoteMedia.quarantined.is_(quarantined))
        async with self.server.db.read() as session:
            rows = (await session.execute(query.offset(offset).limit(limit + 1))).scalars()
            media = [self._remote_json(m) for m in rows]
        return _paged(media, limit, offset, "media")

    async def set_remote_quarantine(
        self, admin: str, origin: str, media_id: str, quarantined: bool
    ) -> dict[str, Any]:
        """Quarantining works before anyone has fetched the media too: a placeholder
        row then blocks it from ever being fetched."""
        target = f"mxc://{origin}/{media_id}"
        async with self.server.transaction() as session:
            row = await session.get(RemoteMedia, (origin, media_id))
            if row is None:
                if not quarantined:
                    raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
                now = now_ms()
                row = RemoteMedia(
                    origin=origin,
                    media_id=media_id,
                    content_type="application/octet-stream",
                    upload_name=None,
                    size=0,
                    sha256="",
                    fetched_ts=0,
                    last_access_ts=now,
                    quarantined=True,
                )
                session.add(row)
            row.quarantined = quarantined
            action = "quarantine_media" if quarantined else "unquarantine_media"
            await self._audit(session, admin, action, target)
            result = self._remote_json(row)
        if not quarantined and row.fetched_ts == 0:
            # A placeholder that was never fetched: nothing left to keep.
            async with self.server.transaction() as session:
                await session.execute(
                    delete(RemoteMedia).where(
                        RemoteMedia.origin == origin,
                        RemoteMedia.media_id == media_id,
                        RemoteMedia.fetched_ts == 0,
                    )
                )
        return result

    async def delete_remote_media(self, admin: str, origin: str, media_id: str) -> dict[str, Any]:
        """Remove the copy. It is fetched again if someone asks for it; quarantine
        it to block it."""
        async with self.server.transaction() as session:
            row = await session.get(RemoteMedia, (origin, media_id))
            if row is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
            await session.delete(row)
            await self._audit(
                session, admin, "delete_media", f"mxc://{origin}/{media_id}", size=row.size
            )
        await self.server.media.store.delete(remote_key(origin, media_id))
        return {"mxc": f"mxc://{origin}/{media_id}", "deleted": True}

    async def purge_remote_media(self, admin: str, older_than_days: float) -> dict[str, Any]:
        result = await self.server.media.remote.purge(int(older_than_days * DAY_MS))
        async with self.server.transaction() as session:
            await self._audit(
                session,
                admin,
                "purge_remote_media",
                "remote_media",
                older_than_days=older_than_days,
                **result,
            )
        return {"older_than_days": older_than_days, **result}

    # --- federation -------------------------------------------------------------------

    async def destinations(self) -> dict[str, Any]:
        outbound = self.server.federation.outbound
        async with self.server.db.read() as session:
            current = await current_stream_position(session, MAIN_STREAM)
            rows = (
                await session.execute(
                    select(FederationDestination).order_by(FederationDestination.destination)
                )
            ).scalars()
            now = now_ms()
            return {
                "mode": self.server.settings.federation.mode,
                "destinations": [
                    {
                        "destination": r.destination,
                        "last_stream": r.last_stream,
                        # Local stream positions not yet acknowledged (an upper bound
                        # on unsent events: not all of them are in shared rooms).
                        "stream_lag": max(current - r.last_stream, 0),
                        "failures": r.failures,
                        "retry_after_ts": r.retry_after_ts or None,
                        "backing_off": r.retry_after_ts > now
                        or outbound.is_backing_off(r.destination),
                    }
                    for r in rows
                ],
            }

    async def retry_destination(self, admin: str, destination: str) -> dict[str, Any]:
        async with self.server.transaction() as session:
            row = await session.get(FederationDestination, destination)
            if row is None:
                raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown destination")
            row.failures = 0
            row.retry_after_ts = 0
            await self._audit(session, admin, "retry_destination", destination)
        self.server.federation.outbound.retry_now(destination, force=True)
        return {"destination": destination, "retrying": True}
