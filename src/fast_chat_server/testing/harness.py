"""An in-process homeserver plus mock GitLab, for tests (yours and ours).

    async with TestHomeserver() as hs:
        alice = await hs.login("alice")
        room = await alice.post("/v3/createRoom", {"name": "Test"})

Every request goes through the real ASGI app, including the full SSO login flow.
"""

from __future__ import annotations

import contextlib
import itertools
import tempfile
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from asgi_lifespan import LifespanManager
from fastapi import FastAPI

from fast_chat_server.app import MatrixServer
from fast_chat_server.core.signing import SigningKey
from fast_chat_server.settings import Settings
from fast_chat_server.testing.mock_oidc import MockUser, create_mock_oidc_app

ISSUER = "https://gitlab.test"
SERVER_NAME = "eng.corp.example"
UI_CALLBACK = "https://ui.test/callback"
PREFIX = "/chat"


class MatrixTestError(AssertionError):
    def __init__(self, status: int, body: Any) -> None:
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body

    @property
    def errcode(self) -> str | None:
        return self.body.get("errcode") if isinstance(self.body, dict) else None


class MatrixTestClient:
    _txn = itertools.count(1)

    def __init__(
        self,
        http: httpx.AsyncClient,
        token: str | None,
        user_id: str | None,
        device_id: str | None = None,
    ) -> None:
        self.http = http
        self.token = token
        self.user_id = user_id
        self.device_id = device_id

    async def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        params: dict[str, Any] | None = None,
        expect: int = 200,
    ) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        url = (
            path
            if path.startswith("/_") or path.startswith(PREFIX)
            else (f"{PREFIX}/_matrix/client{path}")
        )
        resp = await self.http.request(method, url, json=body, params=params, headers=headers)
        data = (
            resp.json()
            if resp.headers.get("content-type", "").startswith("application/json")
            else resp.content
        )
        if resp.status_code != expect:
            raise MatrixTestError(resp.status_code, data)
        return data

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, body: Any = None, **kw: Any) -> Any:
        return await self.request("POST", path, {} if body is None else body, **kw)

    async def put(self, path: str, body: Any = None, **kw: Any) -> Any:
        return await self.request("PUT", path, {} if body is None else body, **kw)

    async def send(
        self, room_id: str, body: str | dict[str, Any], event_type: str = "m.room.message"
    ) -> str:
        content = {"msgtype": "m.text", "body": body} if isinstance(body, str) else body
        result = await self.put(
            f"/v3/rooms/{room_id}/send/{event_type}/t{next(self._txn)}", content
        )
        return str(result["event_id"])

    async def messages(self, room_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """The room's latest timeline events, oldest first."""
        data = await self.get(f"/v3/rooms/{room_id}/messages", params={"dir": "b", "limit": limit})
        return list(reversed(data["chunk"]))

    async def create_room(self, **body: Any) -> str:
        return str((await self.post("/v3/createRoom", body))["room_id"])

    async def sync(self, since: str | None = None, timeout: int = 0, **params: Any) -> Any:
        query: dict[str, Any] = {"timeout": timeout, **params}
        if since:
            query["since"] = since
        return await self.get("/v3/sync", params=query)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


class RoutingTransport(httpx.AsyncBaseTransport):
    """Sends each request to the in-process app registered for its host name."""

    def __init__(self) -> None:
        self.routes: dict[str, httpx.AsyncBaseTransport] = {}
        self.unreachable: set[str] = set()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        transport = self.routes.get(request.url.host)
        if transport is None or request.url.host in self.unreachable:
            raise httpx.ConnectError(f"no test server for {request.url.host}", request=request)
        return await transport.handle_async_request(request)


class FederationNetwork:
    """Several in-process homeservers that federate with each other.

        net = FederationNetwork()
        async with net.homeserver("eng.corp.example") as eng, \
                   net.homeserver("sales.corp.example") as sales:
            ...
            await net.settle()   # wait for federation traffic to finish

    Servers find each other through ``/.well-known/matrix/server`` like real ones.
    All of them share one mock GitLab (users can log in to any of them).
    """

    __test__ = False

    def __init__(self, users: list[MockUser] | None = None) -> None:
        self.transport = RoutingTransport()
        self.oidc_app = create_mock_oidc_app(ISSUER, users=users)
        self.transport.routes[httpx.URL(ISSUER).host] = httpx.ASGITransport(app=self.oidc_app)
        self.servers: list[TestHomeserver] = []

    def homeserver(self, server_name: str, **kwargs: Any) -> TestHomeserver:
        defaults = {"mode": "open", "retry_initial_seconds": 0.05, "retry_max_seconds": 0.2}
        kwargs["federation"] = {**defaults, **kwargs.get("federation", {})}
        hs = TestHomeserver(server_name=server_name, network=self, **kwargs)
        self.transport.routes[server_name] = httpx.ASGITransport(app=hs.app)
        self.servers.append(hs)
        return hs

    def partition(self, server_name: str) -> None:
        """Make ``server_name`` unreachable for other servers (it can still be used)."""
        self.transport.unreachable.add(server_name)

    def heal(self, server_name: str) -> None:
        self.transport.unreachable.discard(server_name)
        for hs in self.servers:
            if hs.server.started:
                hs.server.federation.outbound.retry_now(server_name)

    async def settle(self, timeout: float = 10.0) -> None:
        """Wait until no server has federation or agent work in flight."""
        for _ in range(3):
            for hs in self.servers:
                if hs.server.started:
                    await hs.server.federation.outbound.wait_idle(timeout)
                    await hs.agents_idle(timeout)


class TestHomeserver:
    """Starts a MatrixServer (installed into a host FastAPI app) and a mock GitLab."""

    __test__ = False  # not a pytest test class

    def __init__(
        self,
        database_url: str | None = None,
        users: list[MockUser] | None = None,
        agents: list[Any] | None = None,
        server_name: str = SERVER_NAME,
        network: FederationNetwork | None = None,
        agent_settings: dict[str, Any] | None = None,
        **settings: Any,
    ) -> None:
        """``settings`` override the test defaults; ``agent_settings`` are the
        ``agents`` settings (that keyword is the list of agents to register)."""
        self.server_name = server_name
        self.oidc_app = (
            network.oidc_app if network is not None else create_mock_oidc_app(ISSUER, users=users)
        )
        if database_url is None:
            database_url = f"sqlite+aiosqlite:///{tempfile.mkdtemp(prefix='fcs-db-')}/fcs.db"
        base: dict[str, Any] = {
            "server_name": server_name,
            "database_url": database_url,
            "signing_key": SigningKey.generate("test").to_line(),
            "auth": {
                "gitlab": {
                    "issuer": ISSUER,
                    "client_id": "fcs",
                    "client_secret": "secret",
                    "allowed_groups": ["eng"],
                    "admin_groups": ["eng/chat-admins"],
                },
                "sso_redirect_allowlist": ["https://ui.test/*"],
            },
            "media": {"store_path": tempfile.mkdtemp(prefix="fcs-media-")},
        }
        if agent_settings is not None:
            settings = {**settings, "agents": agent_settings}
        base = _deep_merge(base, settings)
        self.settings = Settings(**base)
        transport: httpx.AsyncBaseTransport = (
            network.transport if network is not None else httpx.ASGITransport(app=self.oidc_app)
        )
        self.server = MatrixServer(self.settings, http_transport=transport)
        for agent in agents or []:
            self.server.agents.register(agent)
        self.app = FastAPI()
        self._stack = contextlib.AsyncExitStack()
        self.http: httpx.AsyncClient | None = None

    def install(self) -> None:
        self.server.install(self.app, client_prefix=PREFIX)

    async def __aenter__(self) -> TestHomeserver:
        if self.server._mode is None:
            self.install()
        await self._stack.enter_async_context(LifespanManager(self.app))
        self.http = await self._stack.enter_async_context(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url=f"https://{self.server_name}"
            )
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()

    async def agents_idle(self, timeout: float = 10.0) -> None:
        """Wait until registered agents have finished reacting to events."""
        if self.server._agents is not None:
            await self.server.agents.wait_idle(timeout)

    def anonymous(self) -> MatrixTestClient:
        assert self.http is not None
        return MatrixTestClient(self.http, None, None)

    async def sso_login_token(self, username: str) -> str:
        """Run the browser part of the SSO flow; return the loginToken."""
        assert self.http is not None
        resp = await self.http.get(
            f"{PREFIX}/_matrix/client/v3/login/sso/redirect",
            params={"redirectUrl": UI_CALLBACK},
        )
        if resp.status_code != 302:
            raise MatrixTestError(resp.status_code, resp.json())
        authorize = httpx.URL(resp.headers["location"]).copy_add_param("login_hint", username)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.oidc_app), base_url=ISSUER
        ) as gitlab:
            resp = await gitlab.get(authorize)
            assert resp.status_code == 302, resp.text
        callback = urlsplit(resp.headers["location"])
        resp = await self.http.get(f"{callback.path}?{callback.query}")
        if resp.status_code != 302:
            raise MatrixTestError(resp.status_code, resp.json())
        final = urlsplit(resp.headers["location"])
        assert final.geturl().startswith(UI_CALLBACK)
        return parse_qs(final.query)["loginToken"][0]

    async def login(self, username: str, *, refresh: bool = False) -> MatrixTestClient:
        token = await self.sso_login_token(username)
        anon = self.anonymous()
        result = await anon.post(
            "/v3/login", {"type": "m.login.token", "token": token, "refresh_token": refresh}
        )
        client = MatrixTestClient(
            anon.http, result["access_token"], result["user_id"], result["device_id"]
        )
        client.login_response = result  # type: ignore[attr-defined]
        return client


@contextlib.asynccontextmanager
async def test_homeserver(**kwargs: Any) -> AsyncIterator[TestHomeserver]:
    async with TestHomeserver(**kwargs) as hs:
        yield hs
