"""Spaces: the room hierarchy under a space."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from fast_chat_server.api.deps import Auth, Server

router = APIRouter(prefix="/v1")


@router.get("/rooms/{room_id}/hierarchy")
async def hierarchy(
    server: Server,
    requester: Auth,
    room_id: str,
    suggested_only: bool = False,
    max_depth: int | None = None,
    limit: int | None = None,
    from_: Annotated[str | None, Query(alias="from")] = None,
) -> dict[str, Any]:
    return await server.spaces.hierarchy(
        requester.user_id,
        room_id,
        suggested_only=suggested_only,
        max_depth=max_depth,
        limit=limit,
        from_token=from_,
    )
