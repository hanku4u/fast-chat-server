# Architecture

fast-chat-server is a Matrix homeserver packaged as a Python library. The host
application (usually an existing FastAPI service) creates one `MatrixServer`,
then either mounts it with `install()` or serves it standalone with `asgi_app`.
Everything else (database, bus, federation sender, agent runtime) hangs off that
one object and lives inside the host's lifespan.

This page is the map. Each subsystem has its own page; see the
[docs index](README.md).

## Layers

```
            HTTP (host FastAPI app or `fcs run`)
                           |
   api/      FastAPI routers: client, media, fcs, admin, federation, keys, well-known
                           |
   services/ business logic: auth, sso, passwords, rooms, spaces, events, state,
             sync, ephemeral, media, remote_media, admin, notifier, serialize,
             llm_providers, connections, secrets
   media_store/ where media files live: local disk or S3
   federation/ server-to-server: client, keyring, inbound, outbound, membership, backfill
   agents/   Pydantic AI runtime (optional extra)
                           |
   core/     pure protocol code: canonical JSON, signing, hashing, redaction,
             room versions, auth rules, state resolution v2 (no I/O)
   storage/  SQLAlchemy models, Database (SQLite/Postgres), Alembic migrations, streams
   bus/      in-memory or Redis/Dragonfly pub/sub and key-value
```

Rules the code follows:

- `core` imports nothing from the rest of the package and does no I/O. It is
  tested against spec vectors and the matrix.org reference libraries.
- `api` modules are thin: they parse the request, call a service and shape the
  response. Validation that the spec defines (error codes, limits) lives in the
  services so federation and agents get the same checks.
- Services hold a reference to the `MatrixServer` and reach each other through
  it (`self.server.events`, `self.server.state`, ...). There is no dependency
  injection container.

## `MatrixServer` (`app.py`)

`MatrixServer(settings, *, http_transport=None)` builds every service in its
constructor but opens no connections. Runtime resources are created in
`startup()` and released in `shutdown()`:

| Resource | Created in `startup()` | Accessor |
|---|---|---|
| Database engine, migrations if `auto_migrate` | `Database(...)`, `upgrade_database` | `server.db` |
| Bus (memory or Redis) | `create_bus(redis_url, namespace=server_name)` | `server.bus` |
| Outgoing HTTP client (GitLab, federation) | `httpx.AsyncClient(transport=http_transport)` | `server.http` |
| Sync notifier | `StreamNotifier(bus).start()` | `server.notifier` |
| Media background tasks, typing tracker, federation sender | `media.start()`, `typing.start()`, `federation.start()` | |
| Extension startup hooks | `on_startup(hook)` (the agent runtime uses this) | |

Accessing `server.db` before startup raises `RuntimeError`. `shutdown()` calls
`begin_shutdown()`, runs hooks in reverse, stops federation, typing and media,
closes the AI provider and connection clients, flushes tracing, then closes the
notifier, HTTP client, bus and database. A hook that raises is logged and the
other hooks still run; the later steps are not wrapped the same way. If
`startup()` fails part-way (Redis unreachable, a hook raising), it calls
`shutdown()` to close what it opened, then re-raises.

The signing key comes from `settings.signing_key` (a key line), else
`signing_key_path` (created if missing), else an ephemeral key with a warning.
See [configuration.md](configuration.md).

### Serving: `install()` vs `asgi_app`

Matrix fixes some paths at the domain root, so the server is a set of sub-apps
rather than one router. `_mounts()` builds them:

| Path | Sub-app | CORS |
|---|---|---|
| `/.well-known/matrix` | well-known (client and server discovery) | `*` |
| `{prefix}/_matrix/client` | Client-Server API, including authenticated media (`/v1/media/...`) | `cors.allow_origins` |
| `{prefix}/_matrix/media` | legacy media paths (`/v3/upload`, `/v3/download`, ...) | `cors.allow_origins` |
| `{prefix}/_fcs/v1` | extensions: SSO callback, agent list, extra routers | `cors.allow_origins` |
| `{prefix}/_fcs/admin/v1` | admin API | `cors.allow_origins` |
| `/_matrix/key` | server signing keys (only if federation is not `disabled`) | none |
| `/_matrix/federation` | Server-Server API (only if federation is not `disabled`) | none |
| `metrics.path` (default `/_fcs/metrics`) | Prometheus endpoint, a plain `Route` (only if metrics are enabled) | none |

- `install(host, client_prefix="/chat")` inserts these routes at the *front* of
  the host's route list (so a host catch-all cannot shadow them) and wraps the
  host's lifespan so the Matrix server starts first and stops last.
- `asgi_app` returns a standalone FastAPI app with the same routes and no prefix,
  plus the bundled web client at `/` when `web_client` is on and the client is
  in the install (`web.py`). `fcs run` uses it.
- A server can be served one way only; a second call raises `RuntimeError`.
- **Shutdown.** Web servers (uvicorn, gunicorn) shut down gracefully: they wait for
  running requests, then cancel what is left after their timeout, which logs a
  traceback. Long-polling `/sync` requests would otherwise always be left. So while
  it runs, the server chains a handler in front of the web server's SIGINT and
  SIGTERM handlers (uvicorn sets them before the app starts) that calls
  `MatrixServer.begin_shutdown()`: waiting `/sync` requests return their (empty)
  answer at once, and new ones don't wait. The web server's handler still runs, and
  is put back when the server stops. Handlers can only be set from the main thread;
  elsewhere, or when the app stops the server another way, call `begin_shutdown()`
  yourself first.

Each sub-app is a separate FastAPI instance with the Matrix error handlers
(`errors.install_error_handlers`), the `ObservabilityMiddleware` labelled with
its API name, and optionally CORS. OpenAPI docs are served per sub-app when
`enable_docs` is on.

`client_base_url` is `public_baseurl` when set, otherwise
`https://{server_name}{client_prefix}`; it is what `/.well-known/matrix/client`
advertises and where SSO redirects return.

### Extension points

| Method | Use |
|---|---|
| `on_startup(hook)` / `on_shutdown(hook)` | async hooks taking the server |
| `add_fcs_router(router)` | extra routes under `{prefix}/_fcs/v1` (may be called after `install()`; the routes are added to the mounted app) |
| `add_event_listener(fn)` | synchronous callback for every newly persisted event, called after commit |
| `server.agents.register(agent)` | register a `MatrixAgent` (see [agents.md](agents.md)) |

## Writes, streams and fan-out

All writes go through `server.transaction()`, a write session from
`Database.write()`. After the transaction commits it:

1. wakes `/sync` long-polls if the session advanced a stream
   (`wake_requested(session)` -> `notifier.wake()`, which also publishes on the
   bus so other workers wake);
2. hands every event recorded under `session.info[NEW_EVENTS_KEY]` to the
   federation sender (`federation.outbound.on_event`) and to each event listener
   (the agent runtime is one).

Because this runs after commit, listeners never see an event that was rolled
back, and a slow listener cannot hold a database lock. Listeners must not block;
the agent runtime and the federation sender only queue work.

Every persisted timeline event gets a position on the `main` stream
(`storage/streams.py`). `/sync` tokens are built from those positions, so "what
is new since token X" is a range query. Backfilled history gets negative
positions from the `backfill` stream so it sorts before everything else and is
never returned by `/sync`. See [storage.md](storage.md) and
[events-and-state.md](events-and-state.md).

## A request, end to end

`PUT {prefix}/_matrix/client/v3/rooms/{room_id}/send/m.room.message/{txn_id}`:

1. `ObservabilityMiddleware` starts a server span and the in-flight gauge.
2. `api/deps.py` resolves the bearer token to a `Requester` (`AuthService`),
   rejecting unknown, expired or deactivated users.
3. `api/client/rooms.py` looks up the transaction ID (`events.lookup_txn`) so a
   retried request returns the original event, then calls the event service to
   build, authorise and persist the event. The room row is locked for the write
   (`SELECT ... FOR UPDATE` on Postgres; SQLite serialises all writes anyway).
4. The transaction commits; the notifier wakes `/sync` waiters; the event goes to
   the federation sender (one queue per remote server in the room) and to the
   agent runtime.
5. Other users' `/sync` long-polls return the event; remote servers receive it in
   a `/send` transaction.

[events-and-state.md](events-and-state.md) walks through the same path with
function names.

## Processes and workers

One `MatrixServer` per process. With Postgres and Redis, several processes can
serve the same server name: the database is the source of truth, and the bus
carries sync wake-ups and short-lived shared state (SSO logins, login tokens,
failed password attempts) between them. Some state is still
per process (typing notifications, federation sender queues and EDUs, agent job
ordering, the backfill retry timer); see [bus.md](bus.md) and the [roadmap](ROADMAP.md). SQLite is single
process only: it uses a process-level write lock.

## Repository layout

```
src/fast_chat_server/
  app.py            MatrixServer, mounting, lifespan, shutdown
  settings.py       pydantic-settings configuration (FCS_ env vars)
  cli.py            `fcs` command
  errors.py         MatrixError, ErrCode, error handlers
  observability.py  Prometheus metrics, OpenTelemetry tracing, middleware
  web.py            serving the bundled web client (`web/`, built at release)
  core/  storage/  bus/  services/  api/  federation/  agents/  testing/
  media_store/      where media files live: local disk or S3
tests/
  unit/             core, storage, bus, CLI, media stores
  integration/      full servers through HTTP (single server and federated pairs)
  e2e/              matrix-js-sdk against real server processes
examples/vue-client Vue 3 + matrix-js-sdk example web client, with browser tests
examples/demo       host app with demo agents that serves the client; two-server compose file
examples/company_tools  example agent tools for GitLab, Jira and Confluence
docs/               this documentation
```
