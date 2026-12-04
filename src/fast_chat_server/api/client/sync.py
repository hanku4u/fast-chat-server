from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter
from sqlalchemy import func, select

from fast_chat_server.api.deps import Auth, Body, Server, require_self
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.storage.models import Filter

router = APIRouter(prefix="/v3")


@router.post("/user/{user_id}/filter")
async def create_filter(
    server: Server, requester: Auth, user_id: str, body: Body
) -> dict[str, Any]:
    require_self(requester, user_id)
    async with server.transaction() as session:
        count = await session.scalar(
            select(func.count()).select_from(Filter).where(Filter.user_id == user_id)
        )
        filter_id = str((count or 0) + 1)
        while await session.get(Filter, (user_id, filter_id)) is not None:
            filter_id = str(int(filter_id) + 1)
        session.add(Filter(user_id=user_id, filter_id=filter_id, json=json.dumps(body)))
    return {"filter_id": filter_id}


@router.get("/user/{user_id}/filter/{filter_id}")
async def get_filter(
    server: Server, requester: Auth, user_id: str, filter_id: str
) -> dict[str, Any]:
    require_self(requester, user_id)
    async with server.db.read() as session:
        row = await session.get(Filter, (user_id, filter_id))
    if row is None:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Filter not found")
    result: dict[str, Any] = json.loads(row.json)
    return result


async def _resolve_filter(server: Server, user_id: str, value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    if value.lstrip().startswith("{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            raise MatrixError(400, ErrCode.BAD_JSON, "Invalid filter JSON") from None
        return parsed if isinstance(parsed, dict) else None
    async with server.db.read() as session:
        row = await session.get(Filter, (user_id, value))
    if row is None:
        raise MatrixError(400, ErrCode.INVALID_PARAM, "Unknown filter")
    stored: dict[str, Any] = json.loads(row.json)
    return stored


@router.get("/sync")
async def sync(
    server: Server,
    requester: Auth,
    since: str | None = None,
    timeout: int = 0,
    filter: str | None = None,
    full_state: bool = False,
    set_presence: str | None = None,
) -> dict[str, Any]:
    filter_json = await _resolve_filter(server, requester.user_id, filter)
    return await server.sync.sync(
        requester, since=since, timeout_ms=timeout, filter_json=filter_json, full_state=full_state
    )
