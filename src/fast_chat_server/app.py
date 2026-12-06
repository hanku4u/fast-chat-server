"""``MatrixServer``: owns the database, bus and signing key, and builds the ASGI apps.

Two ways to serve it:

* ``matrix.install(host_app, client_prefix="/chat")``: the supported mode for an
  existing FastAPI app (decision D1). Matrix requires some paths at the domain
  root, so this mounts:

  - ``/.well-known/matrix``            discovery (clients and servers)
  - ``{client_prefix}/_matrix/client`` Client-Server API
  - ``/_matrix/key``                   signing keys
  - ``/_matrix/federation``            Server-Server API

  and runs the server's startup/shutdown inside the host app's lifespan.

* ``matrix.asgi_app``: a standalone app with all of the above under its own root
  (used by ``fcs run`` and for tests).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import cached_property
from typing import Any

import httpx
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import BaseRoute, Mount, Route
from starlette.types import ASGIApp

from fast_chat_server import __version__, web
from fast_chat_server.api import admin as admin_api
from fast_chat_server.api import fcs as fcs_api
from fast_chat_server.api import keys as key_api
from fast_chat_server.api import media as media_api
from fast_chat_server.api import well_known
from fast_chat_server.api.client import auth as client_auth
from fast_chat_server.api.client import misc as client_misc
from fast_chat_server.api.client import rooms as client_rooms
from fast_chat_server.api.client import spaces as client_spaces
from fast_chat_server.api.client import sync as client_sync
from fast_chat_server.api.client import versions as client_versions
from fast_chat_server.api.federation import media as federation_media
from fast_chat_server.api.federation import server as federation_server
from fast_chat_server.api.federation import version as federation_version
from fast_chat_server.api.metrics import MetricsEndpoint
from fast_chat_server.bus import Bus, create_bus
from fast_chat_server.core.signing import SigningKey, load_or_create_signing_key, sign_json
from fast_chat_server.errors import install_error_handlers
from fast_chat_server.federation.service import FederationService
from fast_chat_server.observability import Metrics, ObservabilityMiddleware, Tracing
from fast_chat_server.services.admin import AdminService
from fast_chat_server.services.auth import AuthService
from fast_chat_server.services.connections import ConnectionsService
from fast_chat_server.services.ephemeral import TypingTracker, UserDataService
from fast_chat_server.services.events import NEW_EVENTS_KEY, EventService
from fast_chat_server.services.llm_providers import LlmProviderService
from fast_chat_server.services.media import MediaService
from fast_chat_server.services.notifier import StreamNotifier, wake_requested
from fast_chat_server.services.rooms import RoomService
from fast_chat_server.services.secrets import SecretBox
from fast_chat_server.services.spaces import SpaceService
from fast_chat_server.services.sso import SsoService
from fast_chat_server.services.state import StateStore
from fast_chat_server.services.sync import SyncService
from fast_chat_server.settings import Settings
from fast_chat_server.storage import Database
from fast_chat_server.storage.migrate import upgrade_database

# Signals that stop the process (Ctrl+C, and what service managers send).
_SHUTDOWN_SIGNALS = (signal.SIGINT, signal.SIGTERM)

logger = logging.getLogger(__name__)

_CORS_HEADERS = ["Authorization", "Content-Type", "X-Requested-With", "Accept"]
_CORS_METHODS = ["GET", "POST", "PUT", "DELETE", "OPTIONS"]


def _load_signing_key(settings: Settings) -> SigningKey:
    if settings.signing_key is not None:
        return SigningKey.from_line(settings.signing_key.get_secret_value())
    if settings.signing_key_path is not None:
        return load_or_create_signing_key(settings.signing_key_path)
    logger.warning(
        "No signing key configured; generated an ephemeral one. Remote servers will "
        "reject this server's events after a restart. Set signing_key_path in production."
    )
    return SigningKey.generate()


def _validate_prefix(prefix: str) -> str:
    if prefix and (not prefix.startswith("/") or prefix.endswith("/")):
        raise ValueError("client_prefix must be '' or start with '/' and not end with '/'")
    return prefix


class MatrixServer:
    def __init__(
        self,
        settings: Settings,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """``http_transport`` replaces the outgoing HTTP transport (GitLab, later
        federation); tests use it to route requests to in-process apps."""
        self.settings = settings
        self.signing_key = _load_signing_key(settings)
        self._client_prefix = ""
        self._mode: str | None = None
        self._db: Database | None = None
        self._bus: Bus | None = None
        self._http_transport = http_transport
        self._http: httpx.AsyncClient | None = None
        self._notifier: StreamNotifier | None = None
        # Our signal handlers, and the ones they replaced: {signal: (ours, previous)}.
        self._signal_handlers: dict[int, tuple[Any, Any]] = {}
        self.metrics = Metrics(settings)
        self.tracing = Tracing(settings)
        self.events = EventService(self)
        self.state = StateStore(self)
        self.federation = FederationService(self)
        self.auth = AuthService(self)
        self.sso = SsoService(self)
        self.rooms = RoomService(self)
        self.spaces = SpaceService(self)
        self.sync = SyncService(self)
        self.typing = TypingTracker(self)
        self.user_data = UserDataService(self)
        self.media = MediaService(self)
        self.admin = AdminService(self)
        self.secrets = SecretBox(settings.agents)
        self.llm = LlmProviderService(self)
        self.connections = ConnectionsService(self)
        self._startup_hooks: list[Callable[[MatrixServer], Awaitable[None]]] = []
        self._shutdown_hooks: list[Callable[[MatrixServer], Awaitable[None]]] = []
        self._extra_fcs_routers: list[APIRouter] = []
        self._event_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._agents: Any = None
        self._fcs_app: FastAPI | None = None

    # --- runtime resources ---------------------------------------------------------

    @property
    def db(self) -> Database:
        if self._db is None:
            raise RuntimeError("MatrixServer has not been started (lifespan not running)")
        return self._db

    @property
    def bus(self) -> Bus:
        if self._bus is None:
            raise RuntimeError("MatrixServer has not been started (lifespan not running)")
        return self._bus

    @property
    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError("MatrixServer has not been started (lifespan not running)")
        return self._http

    @property
    def notifier(self) -> StreamNotifier:
        if self._notifier is None:
            raise RuntimeError("MatrixServer has not been started (lifespan not running)")
        return self._notifier

    @property
    def started(self) -> bool:
        return self._db is not None

    def on_startup(self, hook: Callable[[MatrixServer], Awaitable[None]]) -> None:
        self._startup_hooks.append(hook)

    def on_shutdown(self, hook: Callable[[MatrixServer], Awaitable[None]]) -> None:
        self._shutdown_hooks.append(hook)

    def add_fcs_router(self, router: APIRouter) -> None:
        """Extra routes under ``{client_prefix}/_fcs/v1`` (used by the agents package).

        May be called after ``install()``/``asgi_app``: the routes are added to the
        already mounted app.
        """
        self._extra_fcs_routers.append(router)
        if self._fcs_app is not None:
            self._fcs_app.include_router(router)

    def add_event_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        """Call ``listener(event)`` for each event this process persists, after commit.

        Listeners must not block; schedule work (e.g. put it on a queue) instead.
        """
        self._event_listeners.append(listener)

    @property
    def agent_runtime(self) -> Any:
        """The agent runtime if agents are used, else None (unlike ``agents``, this
        never creates it)."""
        return self._agents

    @property
    def agents(self) -> Any:
        """The LLM agent runtime (needs ``fast-chat-server[agents]``).

        Register agents before the app starts: ``matrix.agents.register(my_agent)``.
        This may come before or after ``install()``, but not once it has started.
        """
        if self._agents is None:
            if self.started:
                raise RuntimeError(
                    "matrix.agents was first used after the server started; register "
                    "agents before the host app starts (before or after install())"
                )
            from fast_chat_server.agents.runtime import AgentRuntime

            self._agents = AgentRuntime(self)
        return self._agents

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """A write transaction; wakes /sync waiters after it commits if it changed streams."""
        async with self.db.write() as session:
            yield session
        if wake_requested(session):
            await self.notifier.wake()
        for event in session.info.get(NEW_EVENTS_KEY, ()):
            if self.federation.enabled:
                self.federation.outbound.on_event(event)
            for listener in self._event_listeners:
                try:
                    listener(event)
                except Exception:
                    logger.exception("event listener failed")

    async def startup(self) -> None:
        if self.started:
            return
        if self.secrets.available:
            self.secrets.check()  # a malformed agents.credentials_key fails here
        db = Database(self.settings.database_url, echo=self.settings.database_echo)
        try:
            if self.settings.auto_migrate:
                await upgrade_database(db)
            bus = create_bus(self.settings.redis_url, namespace=self.settings.server_name)
        except BaseException:
            await db.close()
            raise
        self._db, self._bus = db, bus
        try:
            self._http = httpx.AsyncClient(transport=self._http_transport, timeout=30.0)
            self._notifier = StreamNotifier(bus)
            await self._notifier.start()
            self._watch_shutdown_signals()
            await self.media.start()
            await self.typing.start()
            await self.federation.start()
            for hook in self._startup_hooks:
                await hook(self)
        except BaseException:
            # Close what was opened (database, bus, HTTP client, background tasks):
            # the lifespan's own shutdown won't run when startup fails.
            try:
                await self.shutdown()
            except Exception:
                logger.exception("cleanup after a failed startup failed")
            raise
        if self.settings.auth.dev_login:
            logger.warning(
                "auth.dev_login is on: anyone who can reach this server can sign in as a "
                "new temporary user without credentials. Use it for local development only."
            )
        logger.info(
            "fast-chat-server %s started for %s (db=%s, bus=%s)",
            __version__,
            self.settings.server_name,
            db.dialect,
            bus.backend,
        )

    def begin_shutdown(self) -> None:
        """Tell the server it's about to stop: long-polling ``/sync`` requests return
        now, and new ones return at once, so the web server's graceful shutdown doesn't
        wait for them or cancel them. Called when the process gets SIGINT (Ctrl+C) or
        SIGTERM; call it yourself if your app stops the server some other way."""
        if self._notifier is not None:
            self._notifier.close()

    def _watch_shutdown_signals(self) -> None:
        """Chain a handler in front of the web server's (uvicorn installs its own
        before the app starts) that calls ``begin_shutdown``. The web server only learns
        of the signal, and its requests are only told to stop by cancelling them."""
        if threading.current_thread() is not threading.main_thread():
            return  # signal handlers can only be set from the main thread
        loop = asyncio.get_running_loop()
        for sig in _SHUTDOWN_SIGNALS:
            previous = signal.getsignal(sig)
            if not callable(previous):
                continue  # default or ignored: nothing to run before

            def handler(signum: int, frame: Any, previous: Any = previous) -> None:
                with contextlib.suppress(RuntimeError):  # the loop has closed
                    loop.call_soon_threadsafe(self.begin_shutdown)
                previous(signum, frame)

            signal.signal(sig, handler)
            self._signal_handlers[sig] = (handler, previous)

    def _restore_signal_handlers(self) -> None:
        for sig, (ours, previous) in self._signal_handlers.items():
            # Unless something replaced ours since: then it's theirs to restore.
            if signal.getsignal(sig) is ours:
                signal.signal(sig, previous)
        self._signal_handlers.clear()

    async def shutdown(self) -> None:
        self.begin_shutdown()
        self._restore_signal_handlers()
        for hook in reversed(self._shutdown_hooks):
            try:
                await hook(self)
            except Exception:
                logger.exception("shutdown hook %r failed", hook)
        await self.federation.stop()
        await self.typing.stop()
        await self.media.stop()
        await self.llm.close()
        await self.connections.close()
        self.tracing.shutdown()
        if self._notifier is not None:
            await self._notifier.stop()
            self._notifier = None
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        if self._bus is not None:
            await self._bus.close()
            self._bus = None
        if self._db is not None:
            await self._db.close()
            self._db = None

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        await self.startup()
        try:
            yield
        finally:
            await self.shutdown()

    # --- protocol helpers -------------------------------------------------------------

    @property
    def client_base_url(self) -> str:
        if self.settings.public_baseurl:
            return self.settings.public_baseurl
        return f"https://{self.settings.server_name}{self._client_prefix}"

    def signed_server_keys(self, now_ms: int | None = None) -> dict[str, Any]:
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        verify_key = self.signing_key.verify_key
        body = {
            "server_name": self.settings.server_name,
            "valid_until_ts": now_ms + self.settings.key_validity_period_ms,
            "verify_keys": {verify_key.key_id: {"key": verify_key.public_base64}},
            "old_verify_keys": {
                key_id: {"key": old.key, "expired_ts": old.expired_ts}
                for key_id, old in self.settings.old_verify_keys.items()
                if key_id != verify_key.key_id
            },
        }
        return sign_json(body, self.settings.server_name, self.signing_key)

    # --- ASGI apps --------------------------------------------------------------------

    def _subapp(
        self, title: str, router: APIRouter, *, cors_origins: list[str] | None, api: str
    ) -> FastAPI:
        docs = self.settings.enable_docs
        app = FastAPI(
            title=f"fast-chat-server: {title}",
            version=__version__,
            docs_url="/docs" if docs else None,
            redoc_url=None,
            openapi_url="/openapi.json" if docs else None,
        )
        app.state.matrix_server = self
        install_error_handlers(app)
        app.include_router(router)
        app.add_middleware(
            ObservabilityMiddleware, api=api, metrics=self.metrics, tracing=self.tracing
        )
        if cors_origins:
            app.add_middleware(
                CORSMiddleware,
                allow_origins=cors_origins,
                allow_methods=_CORS_METHODS,
                allow_headers=_CORS_HEADERS,
            )
        return app

    def _mounts(self) -> list[tuple[str, ASGIApp]]:
        client = APIRouter()
        client.include_router(client_versions.router)
        client.include_router(client_auth.router)
        client.include_router(client_rooms.router)
        client.include_router(client_spaces.router)
        client.include_router(client_sync.router)
        client.include_router(client_misc.router)
        client.include_router(media_api.client_router)

        fcs = APIRouter()
        fcs.include_router(fcs_api.router)
        for extra in self._extra_fcs_routers:
            fcs.include_router(extra)
        client_cors = self.settings.cors.allow_origins
        self._fcs_app = self._subapp(
            "fast-chat-server extensions", fcs, cors_origins=client_cors, api="fcs"
        )

        mounts: list[tuple[str, ASGIApp]] = [
            (
                "/.well-known/matrix",
                self._subapp("well-known", well_known.router, cors_origins=["*"], api="well_known"),
            ),
            (
                f"{self._client_prefix}/_matrix/client",
                self._subapp("Client-Server API", client, cors_origins=client_cors, api="client"),
            ),
            (
                f"{self._client_prefix}/_matrix/media",
                self._subapp(
                    "Media (legacy paths)",
                    media_api.legacy_router,
                    cors_origins=client_cors,
                    api="media",
                ),
            ),
            (f"{self._client_prefix}/_fcs/v1", self._fcs_app),
            (
                f"{self._client_prefix}/_fcs/admin/v1",
                self._subapp("Admin API", admin_api.router, cors_origins=client_cors, api="admin"),
            ),
        ]
        if self.settings.federation.mode != "disabled":
            mounts += [
                (
                    "/_matrix/key",
                    self._subapp("keys", key_api.router, cors_origins=None, api="keys"),
                ),
                (
                    "/_matrix/federation",
                    self._subapp(
                        "Server-Server API",
                        self._federation_router(),
                        cors_origins=None,
                        api="federation",
                    ),
                ),
            ]
        return mounts

    @staticmethod
    def _federation_router() -> APIRouter:
        router = APIRouter()
        router.include_router(federation_version.router)
        router.include_router(federation_server.router)
        router.include_router(federation_media.router)
        return router

    def _claim(self, mode: str) -> None:
        if self._mode is not None:
            raise RuntimeError(f"MatrixServer is already served via {self._mode}()")
        self._mode = mode

    def install(self, host: FastAPI, *, client_prefix: str = "") -> None:
        """Mount the Matrix apps into ``host`` and tie startup/shutdown to its lifespan.

        Mounts are placed before the host's existing routes, so a host catch-all
        route cannot shadow Matrix paths.
        """
        self._claim("install")
        self._client_prefix = _validate_prefix(client_prefix)

        host.router.routes[:0] = self._routes()

        host_lifespan: Callable[[Any], AbstractAsyncContextManager[Any]] = (
            host.router.lifespan_context
        )

        @asynccontextmanager
        async def merged_lifespan(app: Any) -> AsyncIterator[Any]:
            async with self.lifespan(), host_lifespan(app) as state:
                yield state

        host.router.lifespan_context = merged_lifespan

    @cached_property
    def asgi_app(self) -> FastAPI:
        """A standalone app serving every Matrix path from its own root."""
        self._claim("asgi_app")

        @asynccontextmanager
        async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
            async with self.lifespan():
                yield

        app = FastAPI(
            title="fast-chat-server",
            version=__version__,
            lifespan=lifespan,
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
        )
        app.router.routes.extend(self._routes())
        if self.settings.web_client:
            if web.bundled():
                app.router.routes.extend(web.routes(self))
            else:
                logger.info("No bundled web client in this install; serving the API only")
        return app

    def _routes(self) -> list[BaseRoute]:
        routes: list[BaseRoute] = [Mount(path, app=app) for path, app in self._mounts()]
        if self.metrics.enabled:
            # A bare ASGI app as endpoint: it handles every method itself.
            routes.append(Route(self.settings.metrics.path, MetricsEndpoint(self)))
        return routes
