"""Login (GitLab SSO + login tokens), refresh, logout, whoami."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import RedirectResponse

from fast_chat_server.api.deps import Auth, Body, Server
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.sso import PROVIDER_ID

router = APIRouter()


@router.get("/v3/login")
async def login_flows(server: Server) -> dict[str, Any]:
    flows: list[dict[str, Any]] = []
    if server.sso.enabled:
        flows.append(
            {
                "type": "m.login.sso",
                "identity_providers": [{"id": PROVIDER_ID, "name": "GitLab", "brand": "gitlab"}],
            }
        )
    flows.append({"type": "m.login.token"})
    return {"flows": flows}


@router.get("/v3/login/sso/redirect")
@router.get("/v3/login/sso/redirect/{idp_id}")
async def sso_redirect(
    server: Server, redirectUrl: str, idp_id: str = PROVIDER_ID
) -> RedirectResponse:
    if idp_id != PROVIDER_ID:
        raise MatrixError(404, ErrCode.NOT_FOUND, f"Unknown identity provider {idp_id}")
    return RedirectResponse(await server.sso.start(redirectUrl), status_code=302)


MAX_DEVICE_ID_LENGTH = 255


@router.post("/v3/login")
async def login(server: Server, body: Body) -> dict[str, Any]:
    login_type = body.get("type")
    if login_type != "m.login.token":
        raise MatrixError(400, ErrCode.UNKNOWN, f"Unsupported login type {login_type!r}")
    token = body.get("token")
    if not isinstance(token, str):
        raise MatrixError(400, ErrCode.MISSING_PARAM, "token is required")
    # Checked before the login token is used up.
    device_id = body.get("device_id")
    if device_id is not None and (
        not isinstance(device_id, str) or not 0 < len(device_id) <= MAX_DEVICE_ID_LENGTH
    ):
        raise MatrixError(
            400,
            ErrCode.INVALID_PARAM,
            f"device_id must be a string of 1 to {MAX_DEVICE_ID_LENGTH} characters",
        )
    display_name = body.get("initial_device_display_name")
    if display_name is not None and not isinstance(display_name, str):
        raise MatrixError(
            400, ErrCode.INVALID_PARAM, "initial_device_display_name must be a string"
        )
    user_id = await server.auth.consume_login_token(token)
    async with server.transaction() as session:
        result = await server.auth.issue_tokens(
            session,
            user_id,
            device_id=device_id,
            device_display_name=display_name,
            want_refresh=bool(body.get("refresh_token")),
        )
    result["home_server"] = server.settings.server_name
    result["well_known"] = {"m.homeserver": {"base_url": server.client_base_url}}
    return result


@router.post("/v3/refresh")
async def refresh(server: Server, body: Body) -> dict[str, Any]:
    token = body.get("refresh_token")
    if not isinstance(token, str):
        raise MatrixError(400, ErrCode.MISSING_PARAM, "refresh_token is required")
    return await server.auth.refresh(token)


@router.post("/v3/logout")
async def logout(server: Server, requester: Auth) -> dict[str, Any]:
    await server.auth.delete_device(requester.user_id, requester.device_id)
    return {}


@router.post("/v3/logout/all")
async def logout_all(server: Server, requester: Auth) -> dict[str, Any]:
    await server.auth.logout_all(requester.user_id)
    return {}


@router.get("/v3/account/whoami")
async def whoami(requester: Auth) -> dict[str, Any]:
    return {"user_id": requester.user_id, "device_id": requester.device_id, "is_guest": False}
