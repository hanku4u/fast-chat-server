"""``/_fcs/v1``: fast-chat-server extensions to the Matrix API (section 9 of the plan)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import RedirectResponse

from fast_chat_server import __version__
from fast_chat_server.api.deps import Server

router = APIRouter()


@router.get("/server")
async def server_info(server: Server) -> dict[str, Any]:
    settings = server.settings
    return {
        "server_name": settings.server_name,
        "version": __version__,
        "client_base_url": server.client_base_url,
        "federation": {"mode": settings.federation.mode},
        "encryption": settings.encryption,
        "sso": {"enabled": server.sso.enabled, "provider": "gitlab"},
        "dev_login": settings.auth.dev_login,
        "default_room_version": settings.default_room_version,
    }


@router.get("/sso/callback")
async def sso_callback(server: Server, code: str, state: str) -> RedirectResponse:
    return RedirectResponse(await server.sso.finish(code, state), status_code=302)
