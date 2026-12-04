"""``/.well-known/matrix/*`` (mounted at the host root)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from fast_chat_server.api.deps import Server

router = APIRouter()


@router.get("/client")
async def well_known_client(server: Server) -> dict[str, Any]:
    return {"m.homeserver": {"base_url": server.client_base_url}}


@router.get("/server")
async def well_known_server(server: Server) -> dict[str, Any]:
    return {"m.server": server.settings.federation_public_host}
