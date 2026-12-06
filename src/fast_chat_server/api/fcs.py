"""``/_fcs/v1``: fast-chat-server extensions to the Matrix API (section 9 of the plan)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from fast_chat_server import __version__
from fast_chat_server.api.deps import Auth, Server
from fast_chat_server.services import passwords
from fast_chat_server.storage.models import UserExternalId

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
        "password_login": settings.auth.password_login,
        "registration": settings.auth.registration if settings.auth.password_login else "admin",
        "password_min_length": settings.auth.password_min_length,
        "default_room_version": settings.default_room_version,
    }


@router.get("/account")
async def account(server: Server, requester: Auth) -> dict[str, Any]:
    """How the caller signs in: whether they have a password (and so can change it
    with /v3/account/password), and which identity providers they're linked to."""
    async with server.db.read() as session:
        has_password = await passwords.stored_hash(session, requester.user_id) is not None
        providers = (
            await session.execute(
                select(UserExternalId.provider).where(UserExternalId.user_id == requester.user_id)
            )
        ).scalars()
        return {
            "user_id": requester.user_id,
            "admin": requester.is_admin,
            "has_password": has_password,
            "identity_providers": sorted(set(providers)),
        }


@router.get("/sso/callback")
async def sso_callback(server: Server, code: str, state: str) -> RedirectResponse:
    return RedirectResponse(await server.sso.finish(code, state), status_code=302)
