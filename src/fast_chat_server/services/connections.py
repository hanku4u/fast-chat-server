"""People's connections to company services (``agents.connections``), so agent
tools can act with the access of the person who asked.

* An admin lists the services (self-hosted GitLab, Jira, Confluence, or any other
  service that takes a token). People never enter addresses, so the services may
  be on private networks.
* People paste a personal access token. It is checked against the service where
  possible ("Connected as ..."), encrypted with ``agents.credentials_key`` (bound to
  the user and the service), and never returned by any API once saved.
* Tools call ``await ctx.deps.connection("jira")`` and get a
  :class:`ServiceConnection`: an HTTP client for that service with the asker's
  token, which only sends requests under the service's base URL. They never see
  the token.
* A token the service refuses (401) is marked ``refused``: the run stops, and the
  person is asked to reconnect.
"""

from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import httpx
from nacl.exceptions import CryptoError
from sqlalchemy import delete, func, select

from fast_chat_server.core.ids import UserID
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import UserConnection

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from fast_chat_server.app import MatrixServer
    from fast_chat_server.settings import ConnectionServiceSettings

logger = logging.getLogger(__name__)

MAX_TOKEN_LENGTH = 4096
MAX_USERNAME_LENGTH = 255

Reason = Literal["missing", "refused", "unreadable", "remote"]


class ConnectionNeeded(Exception):
    """A tool needed a connection the person asking hasn't got, or whose token the
    service refused. The agent stops and asks them to connect; raise it yourself to
    do the same."""

    def __init__(self, service_id: str, name: str, reason: Reason = "missing") -> None:
        self.service_id = service_id
        self.name = name
        self.reason: Reason = reason
        super().__init__(f"{name} ({service_id}): {reason}")


def _bad(message: str) -> MatrixError:
    return MatrixError(400, ErrCode.INVALID_PARAM, message)


def _account_name(body: Any) -> str | None:
    """Who a check response says the token belongs to: "Jane Doe (jdoe)"."""
    if not isinstance(body, dict):
        return None

    def text(key: str) -> str | None:
        value = body.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    display = text("displayName") or text("name")
    login = text("username") or (text("name") if text("displayName") else None)
    name: str | None
    if display and login and login != display:
        name = f"{display} ({login})"
    else:
        name = display or login or text("emailAddress") or text("email")
    return name[:MAX_USERNAME_LENGTH] if name else None


@dataclass
class _Credentials:
    token: str
    username: str | None


class ServiceConnection:
    """An HTTP client for one service, with one person's token. Paths are relative to
    the service's ``base_url``; absolute URLs are only accepted under it (for
    pagination links). Returns ``httpx.Response``s; a 401 raises
    :class:`ConnectionNeeded` and marks the token for reconnecting."""

    def __init__(
        self,
        service: ConnectionsService,
        settings: ConnectionServiceSettings,
        user_id: str,
        credentials: _Credentials,
        account_name: str | None,
    ) -> None:
        self._service = service
        self._settings = settings
        self._credentials = credentials
        self.user_id = user_id
        self.id = settings.id
        self.name = settings.name or settings.id
        self.kind = settings.kind
        self.base_url = settings.base_url
        self.account_name = account_name

    @property
    def username(self) -> str | None:
        return self._credentials.username

    def __repr__(self) -> str:  # never the token
        return f"<ServiceConnection {self.id} for {self.user_id}>"

    def url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            if path == self.base_url or path.startswith((self.base_url + "/", self.base_url + "?")):
                return path
            raise ValueError(f"{path!r} is not under {self.name}'s base URL {self.base_url}")
        if not path.startswith("/"):
            path = "/" + path
        return self.base_url + path

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = self.url(path)
        headers, auth = self._service.auth_for(self._settings, self._credentials)
        kwargs["headers"] = {**(kwargs.get("headers") or {}), **headers}
        if auth is not None:
            kwargs["auth"] = auth
        resp = await self._service.client(self._settings).request(method, url, **kwargs)
        if resp.status_code == 401:
            await self._service.mark_refused(self.user_id, self.id)
            raise ConnectionNeeded(self.id, self.name, "refused")
        return resp

    async def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", path, **kwargs)


class ConnectionsService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._clients: dict[str, httpx.AsyncClient] = {}
        # Tests send requests to ASGI apps instead (see route_to_app).
        self._test_apps: dict[str | None, Any] = {}

    # --- configuration ---------------------------------------------------------------

    @property
    def services(self) -> dict[str, ConnectionServiceSettings]:
        return {s.id: s for s in self.server.settings.agents.connections}

    @property
    def available(self) -> bool:
        return bool(self.server.settings.agents.connections) and self.server.secrets.available

    def service(self, service_id: str) -> ConnectionServiceSettings:
        """The service's settings, or 404."""
        service = self.services.get(service_id)
        if service is None or not self.server.secrets.available:
            raise MatrixError(404, ErrCode.NOT_FOUND, f"No service {service_id!r} here")
        return service

    def name_of(self, service_id: str) -> str:
        service = self.services.get(service_id)
        return (service.name or service.id) if service else service_id

    @staticmethod
    def _associated(user_id: str, service_id: str) -> str:
        return f"connection\x00{user_id}\x00{service_id}"

    # --- HTTP --------------------------------------------------------------------------

    def route_to_app(self, app: Any, service_id: str | None = None) -> None:
        """Send requests for one service (or all of them) to an ASGI app (for tests)."""
        self._test_apps[service_id] = app
        if service_id is None:
            self._clients.clear()
        else:
            self._clients.pop(service_id, None)

    def client(self, settings: ConnectionServiceSettings) -> httpx.AsyncClient:
        client = self._clients.get(settings.id)
        if client is None:
            app = self._test_apps.get(settings.id, self._test_apps.get(None))
            transport: httpx.AsyncBaseTransport | None = (
                httpx.ASGITransport(app=app) if app is not None else None
            )
            verify: ssl.SSLContext | bool = True
            if settings.ca_bundle is not None:
                verify = ssl.create_default_context(cafile=str(settings.ca_bundle))
            client = httpx.AsyncClient(
                transport=transport,
                verify=verify,
                timeout=httpx.Timeout(self.server.settings.agents.connection_timeout_seconds),
            )
            self._clients[settings.id] = client
        return client

    @staticmethod
    def auth_for(
        settings: ConnectionServiceSettings, credentials: _Credentials
    ) -> tuple[dict[str, str], httpx.Auth | None]:
        if settings.auth == "basic":
            return {}, httpx.BasicAuth(credentials.username or "", credentials.token)
        if settings.auth == "header":
            assert settings.header is not None
            return {settings.header: credentials.token}, None
        return {"Authorization": f"Bearer {credentials.token}"}, None

    async def _check(
        self, settings: ConnectionServiceSettings, credentials: _Credentials
    ) -> str | None:
        """Ask the service who the token belongs to. Raises 400 if it's refused or the
        service can't be reached."""
        if settings.check_path is None:
            return None
        name = settings.name or settings.id
        headers, auth = self.auth_for(settings, credentials)
        try:
            resp = await self.client(settings).get(
                settings.base_url + settings.check_path,
                headers={"Accept": "application/json", **headers},
                auth=auth if auth is not None else httpx.USE_CLIENT_DEFAULT,
                timeout=self.server.settings.agents.test_timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise MatrixError(
                400, ErrCode.UNKNOWN, f"Couldn't reach {name}: {exc or type(exc).__name__}"
            ) from None
        if resp.status_code in (401, 403):
            raise MatrixError(
                400,
                ErrCode.FORBIDDEN,
                f"{name} refused the token ({resp.status_code}). Check it's correct, "
                "hasn't expired, and has the access the agents need.",
            )
        if resp.status_code != 200:
            raise MatrixError(400, ErrCode.UNKNOWN, f"{name} answered {resp.status_code}")
        try:
            return _account_name(resp.json())
        except ValueError:
            return None

    # --- stored connections ------------------------------------------------------------

    def describe(self, row: UserConnection, *, hint: bool = True) -> dict[str, Any]:
        service = self.services.get(row.service_id)
        usable = service is not None and row.status == "ok"
        if usable:
            try:
                self.server.secrets.open(
                    self._associated(row.user_id, row.service_id), row.token_encrypted
                )
            except (CryptoError, RuntimeError):
                usable = False
        out: dict[str, Any] = {
            "service": row.service_id,
            "username": row.username,
            "account_name": row.account_name,
            "status": row.status,
            "usable": usable,
            "created_ts": row.created_ts,
            "updated_ts": row.updated_ts,
        }
        if hint:
            out["token_hint"] = row.token_hint
        return out

    async def _rows(self, session: AsyncSession, user_id: str) -> dict[str, UserConnection]:
        rows = (
            await session.execute(select(UserConnection).where(UserConnection.user_id == user_id))
        ).scalars()
        return {r.service_id: r for r in rows}

    async def account(self, user_id: str) -> dict[str, Any]:
        """The services the caller may connect, each with their connection (no token)."""
        async with self.server.db.read() as session:
            rows = await self._rows(session, user_id)
        services = []
        for service in self.services.values() if self.available else []:
            row = rows.get(service.id)
            services.append(
                {
                    "id": service.id,
                    "name": service.name,
                    "kind": service.kind,
                    "base_url": service.base_url,
                    "needs_username": service.auth == "basic",
                    "checks_token": service.check_path is not None,
                    "token_url": service.token_url,
                    "connection": self.describe(row) if row is not None else None,
                }
            )
        return {"available": self.available, "services": services}

    async def connected(self, user_id: str) -> set[str]:
        """The services the person has a usable connection to."""
        if not self.available or not self._is_local(user_id):
            return set()
        async with self.server.db.read() as session:
            rows = await self._rows(session, user_id)
        return {sid for sid, row in rows.items() if self.describe(row, hint=False)["usable"]}

    @staticmethod
    def _check_token(token: Any) -> str:
        if not isinstance(token, str):
            raise _bad("token must be a string")
        plain: str = token.strip()
        if not plain:
            raise _bad("Paste your token")
        if len(plain) > MAX_TOKEN_LENGTH or any(ord(c) < 33 for c in plain):
            raise _bad("That isn't a valid token")
        return plain

    async def save(
        self, user_id: str, service_id: str, token: Any, username: Any = None
    ) -> dict[str, Any]:
        """Check and save a token. Leave ``token`` out to check the saved one again
        (with a new user name, for basic auth)."""
        service = self.service(service_id)
        if service.auth == "basic":
            if not isinstance(username, str) or not username.strip():
                raise _bad(f"Enter your {service.name} user name")
            username = username.strip()
            if len(username) > MAX_USERNAME_LENGTH or any(ord(c) < 32 for c in username):
                raise _bad("That isn't a valid user name")
        else:
            username = None
        associated = self._associated(user_id, service_id)
        if token is None:
            async with self.server.db.read() as session:
                row = await session.get(UserConnection, (user_id, service_id))
            if row is None:
                raise _bad("Paste your token")
            try:
                plain = self.server.secrets.open(associated, row.token_encrypted)
            except CryptoError:
                raise _bad("Your saved token can't be read any more: paste it again") from None
        else:
            plain = self._check_token(token)
        account_name = await self._check(service, _Credentials(plain, username))
        now = now_ms()
        async with self.server.transaction() as session:
            row = await session.get(UserConnection, (user_id, service_id))
            if row is None:
                row = UserConnection(user_id=user_id, service_id=service_id, created_ts=now)
                session.add(row)
            row.username = username
            row.token_encrypted = self.server.secrets.seal(associated, plain)
            row.token_hint = plain[-4:] if len(plain) >= 12 else None
            row.account_name = account_name
            row.status = "ok"
            row.updated_ts = now
        logger.info("%s connected %s", user_id, service_id)
        return self.describe(row)

    async def remove(self, user_id: str, service_id: str) -> bool:
        async with self.server.transaction() as session:
            result = await session.execute(
                delete(UserConnection).where(
                    UserConnection.user_id == user_id, UserConnection.service_id == service_id
                )
            )
        return bool(getattr(result, "rowcount", 0))

    async def mark_refused(self, user_id: str, service_id: str) -> None:
        logger.info("%s refused %s's token: reconnect needed", service_id, user_id)
        async with self.server.transaction() as session:
            row = await session.get(UserConnection, (user_id, service_id))
            if row is not None:
                row.status = "refused"
                row.updated_ts = now_ms()

    async def counts(self, session: AsyncSession) -> dict[str, int]:
        """How many people connected each service."""
        rows = await session.execute(
            select(UserConnection.service_id, func.count()).group_by(UserConnection.service_id)
        )
        return {service_id: int(n) for service_id, n in rows}

    # --- for agent tools ---------------------------------------------------------------

    def _is_local(self, user_id: str) -> bool:
        return UserID.parse(user_id).server_name == self.server.settings.server_name

    async def connect(self, user_id: str, service_id: str) -> ServiceConnection:
        """The person's connection to a service. Raises :class:`ConnectionNeeded` if
        they have none that can be used."""
        settings = self.services.get(service_id)
        if settings is None:
            raise LookupError(f"no connection service {service_id!r}: add it to agents.connections")
        name = settings.name or settings.id
        if not self._is_local(user_id):
            raise ConnectionNeeded(service_id, name, "remote")
        async with self.server.db.read() as session:
            row = await session.get(UserConnection, (user_id, service_id))
        if row is None:
            raise ConnectionNeeded(service_id, name, "missing")
        if row.status != "ok":
            raise ConnectionNeeded(service_id, name, "refused")
        try:
            token = self.server.secrets.open(
                self._associated(user_id, service_id), row.token_encrypted
            )
        except CryptoError:
            logger.warning(
                "can't decrypt %s's %s token: was the credentials key changed?",
                user_id,
                service_id,
            )
            raise ConnectionNeeded(service_id, name, "unreadable") from None
        return ServiceConnection(
            self, settings, user_id, _Credentials(token, row.username), row.account_name
        )

    async def close(self) -> None:
        clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            await client.aclose()
