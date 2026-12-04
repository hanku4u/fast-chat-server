"""``/_matrix/key/v2/server``: this server's signing keys (mounted at the host root)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from fast_chat_server.api.deps import Server

router = APIRouter()


@router.get("/v2/server")
async def server_keys(server: Server) -> dict[str, Any]:
    return server.signed_server_keys()
