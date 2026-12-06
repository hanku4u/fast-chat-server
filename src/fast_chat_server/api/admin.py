"""``/_fcs/admin/v1``: the server admin API (users, rooms, media, federation).

Callers need an access token of a server admin: a user in one of
``auth.gitlab.admin_groups`` when they last signed in, or one made admin with
``fcs user add --admin`` or ``POST /users/{id}/admin``. Lists are paged with
``limit`` and ``from``; a response with ``next_from`` has more.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from fast_chat_server.api.deps import Auth, Body, Server
from fast_chat_server.core.ids import InvalidIdError, parse_server_name
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.auth import Requester
from fast_chat_server.services.media import MEDIA_ID

router = APIRouter()


def require_admin(requester: Auth) -> Requester:
    if not requester.is_admin:
        raise MatrixError(403, ErrCode.FORBIDDEN, "You are not a server admin")
    return requester


Admin = Annotated[Requester, Depends(require_admin)]
Offset = Annotated[int, Query(alias="from", ge=0)]


# --- server ------------------------------------------------------------------------------


@router.get("/server")
async def server_info(server: Server, _admin: Admin) -> dict[str, Any]:
    return await server.admin.server_info()


@router.get("/audit")
async def audit_log(
    server: Server, _admin: Admin, limit: int = 100, from_: Offset = 0, target: str | None = None
) -> dict[str, Any]:
    return await server.admin.audit_log(limit, from_, target)


# --- users -------------------------------------------------------------------------------


@router.get("/users")
async def list_users(
    server: Server,
    _admin: Admin,
    limit: int = 100,
    from_: Offset = 0,
    search: str | None = None,
    deactivated: bool | None = None,
) -> dict[str, Any]:
    return await server.admin.list_users(limit, from_, search, deactivated)


@router.post("/users")
async def create_user(server: Server, admin: Admin, body: Body) -> dict[str, Any]:
    """Create a password user: ``username``, ``password``, optional ``display_name``
    and ``admin``. Needs ``auth.password_login``."""
    username = body.get("username")
    if not isinstance(username, str) or not username:
        raise MatrixError(400, ErrCode.MISSING_PARAM, "username is required")
    display_name = body.get("display_name")
    if display_name is not None and not isinstance(display_name, str):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "display_name must be a string")
    is_admin = body.get("admin", False)
    if not isinstance(is_admin, bool):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "admin must be a boolean")
    return await server.admin.create_user(
        admin.user_id, username, body.get("password"), display_name=display_name, is_admin=is_admin
    )


@router.post("/users/{user_id}/password")
async def set_password(server: Server, admin: Admin, user_id: str, body: Body) -> dict[str, Any]:
    """Set a user's password (``password``); ``logout_devices`` (default true) signs
    them out everywhere."""
    logout_devices = body.get("logout_devices", True)
    if not isinstance(logout_devices, bool):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "logout_devices must be a boolean")
    return await server.admin.set_password(
        admin.user_id, user_id, body.get("password"), logout_devices=logout_devices
    )


@router.post("/users/{user_id}/admin")
async def set_admin(server: Server, admin: Admin, user_id: str, body: Body) -> dict[str, Any]:
    """Grant or remove server admin rights (``admin``: true or false). For GitLab
    users it lasts until their next sign-in, which applies auth.gitlab.admin_groups."""
    is_admin = body.get("admin")
    if not isinstance(is_admin, bool):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "admin must be a boolean")
    return await server.admin.set_admin(admin.user_id, user_id, is_admin)


@router.get("/users/{user_id}")
async def get_user(server: Server, _admin: Admin, user_id: str) -> dict[str, Any]:
    return await server.admin.get_user(user_id)


@router.post("/users/{user_id}/deactivate")
async def deactivate_user(server: Server, admin: Admin, user_id: str, body: Body) -> dict[str, Any]:
    leave_rooms = body.get("leave_rooms", True)
    if not isinstance(leave_rooms, bool):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "leave_rooms must be a boolean")
    return await server.admin.deactivate_user(admin.user_id, user_id, leave_rooms=leave_rooms)


@router.post("/users/{user_id}/reactivate")
async def reactivate_user(server: Server, admin: Admin, user_id: str) -> dict[str, Any]:
    return await server.admin.reactivate_user(admin.user_id, user_id)


@router.delete("/users/{user_id}/llm")
async def remove_llm_provider(server: Server, admin: Admin, user_id: str) -> dict[str, Any]:
    return await server.admin.remove_llm_provider(admin.user_id, user_id)


@router.delete("/users/{user_id}/connections/{service_id}")
async def remove_connection(
    server: Server, admin: Admin, user_id: str, service_id: str
) -> dict[str, Any]:
    return await server.admin.remove_connection(admin.user_id, user_id, service_id)


@router.post("/users/{user_id}/logout")
async def logout_user(server: Server, admin: Admin, user_id: str) -> dict[str, Any]:
    return await server.admin.logout_user(admin.user_id, user_id)


# --- rooms -------------------------------------------------------------------------------


@router.get("/rooms")
async def list_rooms(
    server: Server, _admin: Admin, limit: int = 100, from_: Offset = 0, search: str | None = None
) -> dict[str, Any]:
    return await server.admin.list_rooms(limit, from_, search)


@router.get("/rooms/{room_id}")
async def get_room(server: Server, _admin: Admin, room_id: str) -> dict[str, Any]:
    return await server.admin.get_room(room_id)


@router.post("/rooms/{room_id}/shutdown")
async def shutdown_room(server: Server, admin: Admin, room_id: str, body: Body) -> dict[str, Any]:
    reason = body.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "reason must be a string")
    return await server.admin.shutdown_room(admin.user_id, room_id, reason)


@router.post("/rooms/{room_id}/unblock")
async def unblock_room(server: Server, admin: Admin, room_id: str) -> dict[str, Any]:
    return await server.admin.unblock_room(admin.user_id, room_id)


# --- media -------------------------------------------------------------------------------


@router.get("/media")
async def list_media(
    server: Server,
    _admin: Admin,
    limit: int = 100,
    from_: Offset = 0,
    user_id: str | None = None,
    quarantined: bool | None = None,
) -> dict[str, Any]:
    return await server.admin.list_media(limit, from_, user_id, quarantined)


@router.get("/media/remote")
async def list_remote_media(
    server: Server,
    _admin: Admin,
    limit: int = 100,
    from_: Offset = 0,
    origin: str | None = None,
    quarantined: bool | None = None,
) -> dict[str, Any]:
    """Copies of other servers' media kept here, most recently viewed first."""
    return await server.admin.list_remote_media(limit, from_, origin, quarantined)


@router.post("/media/remote/purge")
async def purge_remote_media(server: Server, admin: Admin, body: Body) -> dict[str, Any]:
    """Remove copies not viewed for ``older_than_days`` (default:
    ``media.remote_cache_days``). Quarantined copies are kept."""
    days = body.get("older_than_days", server.settings.media.remote_cache_days)
    if isinstance(days, bool) or not isinstance(days, int | float) or days < 0:
        raise MatrixError(400, ErrCode.INVALID_PARAM, "older_than_days must be a number >= 0")
    return await server.admin.purge_remote_media(admin.user_id, float(days))


@router.post("/media/remote/{origin}/{media_id}/quarantine")
async def quarantine_remote_media(
    server: Server, admin: Admin, origin: str, media_id: str
) -> dict[str, Any]:
    _check_remote(server, origin, media_id)
    return await server.admin.set_remote_quarantine(admin.user_id, origin, media_id, True)


@router.post("/media/remote/{origin}/{media_id}/unquarantine")
async def unquarantine_remote_media(
    server: Server, admin: Admin, origin: str, media_id: str
) -> dict[str, Any]:
    _check_remote(server, origin, media_id)
    return await server.admin.set_remote_quarantine(admin.user_id, origin, media_id, False)


@router.delete("/media/remote/{origin}/{media_id}")
async def delete_remote_media(
    server: Server, admin: Admin, origin: str, media_id: str
) -> dict[str, Any]:
    _check_remote(server, origin, media_id)
    return await server.admin.delete_remote_media(admin.user_id, origin, media_id)


def _check_remote(server: Server, origin: str, media_id: str) -> None:
    if origin == server.settings.server_name:
        raise MatrixError(400, ErrCode.INVALID_PARAM, "That's this server: use /media/{mediaId}")
    try:
        parse_server_name(origin)
    except (InvalidIdError, ValueError):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "Invalid server name") from None
    if not MEDIA_ID.match(media_id):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "Invalid media ID")


@router.post("/media/{media_id}/quarantine")
async def quarantine_media(server: Server, admin: Admin, media_id: str) -> dict[str, Any]:
    return await server.admin.set_quarantine(admin.user_id, media_id, True)


@router.post("/media/{media_id}/unquarantine")
async def unquarantine_media(server: Server, admin: Admin, media_id: str) -> dict[str, Any]:
    return await server.admin.set_quarantine(admin.user_id, media_id, False)


@router.delete("/media/{media_id}")
async def delete_media(server: Server, admin: Admin, media_id: str) -> dict[str, Any]:
    return await server.admin.delete_media(admin.user_id, media_id)


# --- federation --------------------------------------------------------------------------


@router.get("/federation/destinations")
async def destinations(server: Server, _admin: Admin) -> dict[str, Any]:
    return await server.admin.destinations()


@router.post("/federation/destinations/{destination}/retry")
async def retry_destination(server: Server, admin: Admin, destination: str) -> dict[str, Any]:
    return await server.admin.retry_destination(admin.user_id, destination)
