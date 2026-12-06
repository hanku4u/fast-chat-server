"""Login (passwords, GitLab SSO, login tokens), registration, password changes,
refresh, logout, whoami."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter
from fastapi.responses import RedirectResponse

from fast_chat_server.api.deps import Auth, Body, Server
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services import passwords
from fast_chat_server.services.sso import PROVIDER_ID
from fast_chat_server.storage.models import User

router = APIRouter()


@router.get("/v3/login")
async def login_flows(server: Server) -> dict[str, Any]:
    flows: list[dict[str, Any]] = []
    if server.settings.auth.password_login:
        flows.append({"type": "m.login.password"})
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


def _device_params(body: dict[str, Any]) -> tuple[str | None, str | None]:
    """device_id and initial_device_display_name, checked."""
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
    return device_id, display_name


def _login_user(body: dict[str, Any]) -> str:
    """The user name of an m.login.password request: identifier, or the older user."""
    identifier = body.get("identifier")
    if isinstance(identifier, dict):
        if identifier.get("type") != "m.id.user":
            raise MatrixError(
                400, ErrCode.UNKNOWN, "Only user identifiers (m.id.user) are supported"
            )
        user = identifier.get("user")
    else:
        user = body.get("user")
    if not isinstance(user, str) or not user:
        raise MatrixError(400, ErrCode.MISSING_PARAM, "identifier.user is required")
    return user


async def _sign_in(
    server: Server, user_id: str, body: dict[str, Any], device: tuple[str | None, str | None]
) -> dict[str, Any]:
    device_id, display_name = device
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


@router.post("/v3/login")
async def login(server: Server, body: Body) -> dict[str, Any]:
    login_type = body.get("type")
    if login_type == "m.login.password" and server.settings.auth.password_login:
        device = _device_params(body)
        password = body.get("password")
        if not isinstance(password, str):
            raise MatrixError(400, ErrCode.MISSING_PARAM, "password is required")
        user_id = await server.auth.check_password(_login_user(body), password)
        return await _sign_in(server, user_id, body, device)
    if login_type != "m.login.token":
        raise MatrixError(400, ErrCode.UNKNOWN, f"Unsupported login type {login_type!r}")
    token = body.get("token")
    if not isinstance(token, str):
        raise MatrixError(400, ErrCode.MISSING_PARAM, "token is required")
    # Checked before the login token is used up.
    device = _device_params(body)
    user_id = await server.auth.consume_login_token(token)
    return await _sign_in(server, user_id, body, device)


def _registration_open(server: Server) -> bool:
    auth = server.settings.auth
    return auth.password_login and auth.registration == "open"


def _dummy_stage(body: dict[str, Any]) -> None:
    """User-interactive auth with one m.login.dummy stage: 401 until it's done."""
    auth = body.get("auth")
    if not isinstance(auth, dict) or auth.get("type") != "m.login.dummy":
        raise MatrixError(
            401,
            ErrCode.UNAUTHORIZED,
            "Complete the m.login.dummy stage",
            session=secrets.token_urlsafe(16),
            flows=[{"stages": ["m.login.dummy"]}],
            params={},
            completed=[],
        )


@router.post("/v3/register")
async def register(server: Server, body: Body, kind: str = "user") -> dict[str, Any]:
    """Create an account, in one of two ways:

    - ``auth.password_login`` with ``auth.registration = "open"``: a user with the
      ``username`` and ``password`` given.
    - ``auth.dev_login`` (local development): a temporary user with a random name.
      A requested ``username`` and ``password`` are ignored, and the user can't sign
      in again after signing out.

    Both use user-interactive auth with the single stage ``m.login.dummy``.
    """
    password_registration = _registration_open(server)
    if not password_registration and not server.settings.auth.dev_login:
        raise MatrixError(403, ErrCode.FORBIDDEN, "Registration is disabled")
    if kind != "user":
        raise MatrixError(403, ErrCode.GUEST_ACCESS_FORBIDDEN, "Guest access is not supported")
    _dummy_stage(body)
    device = _device_params(body)
    username = body.get("username")
    if password_registration and (username is not None or not server.settings.auth.dev_login):
        if not isinstance(username, str) or not username:
            raise MatrixError(400, ErrCode.MISSING_PARAM, "username is required")
        user_id = await server.auth.register_password_user(username, body.get("password"))
    else:
        async with server.transaction() as session:
            user_id = await server.auth.create_dev_user(session)
    if body.get("inhibit_login") is True:
        return {"user_id": user_id, "home_server": server.settings.server_name}
    result = await _sign_in(server, user_id, body, device)
    result.pop("well_known")
    return result


@router.get("/v3/register/available")
async def username_available(server: Server, username: str) -> dict[str, Any]:
    if not _registration_open(server):
        raise MatrixError(403, ErrCode.FORBIDDEN, "Registration is disabled")
    user_id = passwords.user_id_for(username, server.settings.server_name)
    async with server.db.read() as session:
        if await session.get(User, user_id) is not None:
            raise MatrixError(400, ErrCode.USER_IN_USE, "That user name is taken")
    return {"available": True}


@router.post("/v3/account/password")
async def change_password(server: Server, requester: Auth, body: Body) -> dict[str, Any]:
    """Change your password. User-interactive auth with one m.login.password stage:
    the current password. ``logout_devices`` (default true) signs out your other
    devices."""
    if not server.settings.auth.password_login:
        raise MatrixError(403, ErrCode.FORBIDDEN, "Password login is disabled")
    auth = body.get("auth")
    if not isinstance(auth, dict) or auth.get("type") != "m.login.password":
        raise MatrixError(
            401,
            ErrCode.UNAUTHORIZED,
            "Confirm your current password",
            session=secrets.token_urlsafe(16),
            flows=[{"stages": ["m.login.password"]}],
            params={},
            completed=[],
        )
    current = auth.get("password")
    if not isinstance(current, str):
        raise MatrixError(400, ErrCode.MISSING_PARAM, "auth.password is required")
    # The identifier is optional here; when given, it has to be the caller.
    if isinstance(auth.get("identifier"), dict) or isinstance(auth.get("user"), str):
        claimed = passwords.user_id_for(_login_user(auth), server.settings.server_name)
        if claimed != requester.user_id:
            raise MatrixError(403, ErrCode.FORBIDDEN, "You can only change your own password")
    await server.auth.check_password(requester.user_id, current)
    logout_devices = body.get("logout_devices", True)
    if not isinstance(logout_devices, bool):
        raise MatrixError(400, ErrCode.INVALID_PARAM, "logout_devices must be a boolean")
    await server.auth.change_password(
        requester.user_id,
        body.get("new_password"),
        logout_devices=logout_devices,
        keep_device=requester.device_id,
    )
    return {}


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
