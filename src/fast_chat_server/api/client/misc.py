"""Profile, account data, capabilities, push rules, devices, user directory, presence."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy import or_, select

from fast_chat_server.api.deps import Auth, Body, Server, require_self
from fast_chat_server.core.room_versions import CREATABLE_ROOM_VERSIONS, KNOWN_ROOM_VERSIONS
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.util import LIKE_ESCAPE, contains_pattern, int_param
from fast_chat_server.storage.models import Device, User

router = APIRouter(prefix="/v3")


@router.get("/capabilities")
async def capabilities(server: Server, requester: Auth) -> dict[str, Any]:
    return {
        "capabilities": {
            "m.room_versions": {
                "default": server.settings.default_room_version,
                "available": {
                    v: "stable" if v in CREATABLE_ROOM_VERSIONS else "unstable"
                    for v in KNOWN_ROOM_VERSIONS
                },
            },
            "m.change_password": {"enabled": False},
            "m.set_displayname": {"enabled": True},
            "m.set_avatar_url": {"enabled": True},
            "m.3pid_changes": {"enabled": False},
            "m.get_login_token": {"enabled": False},
        }
    }


# --- push rules (stored nowhere yet; clients need the endpoints to exist) ----------------

EMPTY_RULESET: dict[str, list[Any]] = {
    "override": [],
    "content": [],
    "room": [],
    "sender": [],
    "underride": [],
}


@router.get("/pushrules/")
@router.get("/pushrules")
async def push_rules(requester: Auth) -> dict[str, Any]:
    return {"global": EMPTY_RULESET}


@router.get("/pushers")
async def pushers(requester: Auth) -> dict[str, Any]:
    return {"pushers": []}


# --- profile ------------------------------------------------------------------------------


@router.get("/profile/{user_id}")
async def get_profile(server: Server, user_id: str) -> dict[str, Any]:
    async with server.db.read() as session:
        return await server.rooms.profile(session, user_id)


@router.get("/profile/{user_id}/{field}")
async def get_profile_field(server: Server, user_id: str, field: str) -> dict[str, Any]:
    if field not in ("displayname", "avatar_url"):
        raise MatrixError(404, ErrCode.NOT_FOUND, "Unknown profile field")
    async with server.db.read() as session:
        profile = await server.rooms.profile(session, user_id)
    if field not in profile:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Profile field not set")
    return {field: profile[field]}


@router.put("/profile/{user_id}/{field}")
async def set_profile_field(
    server: Server, requester: Auth, user_id: str, field: str, body: Body
) -> dict[str, Any]:
    require_self(requester, user_id)
    if field not in ("displayname", "avatar_url"):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "Unknown profile field")
    value = body.get(field)
    if value is not None and not isinstance(value, str):
        raise MatrixError(400, ErrCode.INVALID_PARAM, f"{field} must be a string")
    await server.rooms.set_profile(user_id, field, value)
    return {}


# --- account data ------------------------------------------------------------------------


@router.put("/user/{user_id}/account_data/{data_type}")
async def put_account_data(
    server: Server, requester: Auth, user_id: str, data_type: str, body: Body
) -> dict[str, Any]:
    require_self(requester, user_id)
    await server.user_data.set_account_data(user_id, "", data_type, body)
    return {}


@router.get("/user/{user_id}/account_data/{data_type}")
async def get_account_data(
    server: Server, requester: Auth, user_id: str, data_type: str
) -> dict[str, Any]:
    require_self(requester, user_id)
    data = await server.user_data.get_account_data(user_id, "", data_type)
    if data is None:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Account data not found")
    return data


@router.put("/user/{user_id}/rooms/{room_id}/account_data/{data_type}")
async def put_room_account_data(
    server: Server, requester: Auth, user_id: str, room_id: str, data_type: str, body: Body
) -> dict[str, Any]:
    require_self(requester, user_id)
    await server.user_data.set_account_data(user_id, room_id, data_type, body)
    return {}


@router.get("/user/{user_id}/rooms/{room_id}/account_data/{data_type}")
async def get_room_account_data(
    server: Server, requester: Auth, user_id: str, room_id: str, data_type: str
) -> dict[str, Any]:
    require_self(requester, user_id)
    data = await server.user_data.get_account_data(user_id, room_id, data_type)
    if data is None:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Account data not found")
    return data


# --- user directory ------------------------------------------------------------------------


@router.post("/user_directory/search")
async def user_directory(server: Server, requester: Auth, body: Body) -> dict[str, Any]:
    term = str(body.get("search_term", "")).strip().lower()
    limit = max(1, min(int_param(body.get("limit"), "limit", 10), 50))
    pattern = contains_pattern(term)
    async with server.db.read() as session:
        rows = list(
            (
                await session.execute(
                    select(User)
                    .where(
                        User.is_deactivated.is_(False),
                        or_(
                            User.user_id.ilike(pattern, escape=LIKE_ESCAPE),
                            User.display_name.ilike(pattern, escape=LIKE_ESCAPE),
                        ),
                    )
                    .order_by(User.user_id)
                    .limit(limit + 1)
                )
            ).scalars()
        )
    results = [
        {"user_id": u.user_id, "display_name": u.display_name, "avatar_url": u.avatar_url}
        for u in rows[:limit]
    ]
    return {"results": results, "limited": len(rows) > limit}


# --- devices -------------------------------------------------------------------------------


def _device(d: Device) -> dict[str, Any]:
    return {
        "device_id": d.device_id,
        "display_name": d.display_name,
        "last_seen_ts": d.last_seen_ts,
        "last_seen_ip": d.last_seen_ip,
    }


@router.get("/devices")
async def devices(server: Server, requester: Auth) -> dict[str, Any]:
    async with server.db.read() as session:
        rows = (
            await session.execute(select(Device).where(Device.user_id == requester.user_id))
        ).scalars()
        return {"devices": [_device(d) for d in rows]}


@router.get("/devices/{device_id}")
async def get_device(server: Server, requester: Auth, device_id: str) -> dict[str, Any]:
    async with server.db.read() as session:
        row = await session.get(Device, (requester.user_id, device_id))
    if row is None:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Device not found")
    return _device(row)


@router.put("/devices/{device_id}")
async def update_device(
    server: Server, requester: Auth, device_id: str, body: Body
) -> dict[str, Any]:
    async with server.transaction() as session:
        row = await session.get(Device, (requester.user_id, device_id))
        if row is None:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Device not found")
        if "display_name" in body:
            row.display_name = body["display_name"]
    return {}


@router.delete("/devices/{device_id}")
async def delete_device(server: Server, requester: Auth, device_id: str) -> dict[str, Any]:
    # No user-interactive auth: the access token is the proof (SSO-only accounts).
    await server.auth.delete_device(requester.user_id, device_id)
    return {}


# --- presence (not tracked yet; minimal so clients don't error) ------------------------------


@router.get("/presence/{user_id}/status")
async def get_presence(requester: Auth, user_id: str) -> dict[str, Any]:
    return {"presence": "offline"}


@router.put("/presence/{user_id}/status")
async def set_presence(requester: Auth, user_id: str, body: Body) -> dict[str, Any]:
    require_self(requester, user_id)
    return {}
