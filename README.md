# fast-chat-server

A [Matrix](https://spec.matrix.org) homeserver packaged as a mountable FastAPI
sub-application. It's built for small deployments (departments inside a large
company): each department runs its own server, servers federate with each other,
and frontend teams build their own clients with `matrix-js-sdk`.

- **Storage:** SQLite (single process, zero ops) or Postgres (multiple workers).
- **Optional Redis or Dragonfly** for shared caches and cross-worker notifications.
- **Login:** user names and passwords, and/or GitLab SSO (OpenID Connect)
  limited to configured GitLab groups.
- **A web client included:** `pip install` and `fcs run` give you a working chat
  app in the browser.
- **LLM agents** defined in Python on top of Pydantic AI. They appear in rooms as
  ordinary users.

New here? [Getting started, step by step](docs/getting-started.md) takes you from an
empty computer to a team chat with AI agents, with every command explained. Developers
in a hurry: the [quick start](docs/quickstart.md). Developer
documentation, one page per part of the code, is in [`docs/`](docs/README.md). What is missing and planned next is in
[`docs/ROADMAP.md`](docs/ROADMAP.md); the original design and decisions log is
[`docs/PLAN.md`](docs/PLAN.md).

> **Status: prototype.** Servers work end to end with `matrix-js-sdk`: SSO login,
> rooms, messages, sync, media and agents. Department servers federate with each
> other: invites, joins, messages, state and typing cross servers, and conflicting
> changes are settled with state resolution v2. Frontend teams should start with
> [`docs/frontend-guide.md`](docs/frontend-guide.md) and the Vue example in
> [`examples/vue-client`](examples/vue-client).

## Quick start

The smallest setup: SQLite, user names and passwords, and the bundled web client.

```bash
pip install 'fast-chat-server[server]'
export FCS_SERVER_NAME=localhost FCS_AUTH__PASSWORD_LOGIN=true
export FCS_SIGNING_KEY_PATH=./signing.key
fcs user add admin --admin      # asks for a password
fcs run                         # http://localhost:8008
```

Open http://localhost:8008 and sign in as `admin`. Create more users in the
admin console (*Server admin > Users > Create user*), or let people sign up
themselves with `FCS_AUTH__REGISTRATION=open`. Data goes to `fcs.db` and
`media_store/` in the current directory.

[`docs/quickstart.md`](docs/quickstart.md) gets you from nothing to chatting
with an agent in a few minutes, three ways: the Docker demo, the demo from a
checkout, or the server mounted in your own FastAPI app. The fastest:

```bash
docker compose -f examples/demo/docker-compose.yml up --build
```

This starts two department servers that federate with each other, each serving
the example web client with two scripted demo agents (no LLM key needed):
`eng.localhost` on http://localhost:8008 (sign in as alice, bob or admin) and
`sales.localhost` on http://localhost:8009 (carol). The mock GitLab has no
passwords. [`examples/demo`](examples/demo) has a tour, and steps to run one
server without Docker.

## Mounting into an existing FastAPI app

```python
from fastapi import FastAPI
from fast_chat_server import MatrixServer, Settings

app = FastAPI()

matrix = MatrixServer(
    Settings(
        server_name="eng.corp.example",
        database_url="postgresql+asyncpg://fcs:secret@db/fcs",
        signing_key_path="/secrets/signing.key",  # created on first start if missing
        redis_url="redis://dragonfly:6379/0",  # optional
    )
)
matrix.install(app, client_prefix="/chat")
```

`install()` mounts these paths, ahead of the host's own routes:

| Path | Purpose |
|---|---|
| `/.well-known/matrix/*` | discovery for clients and servers |
| `/chat/_matrix/client/*` | Client-Server API (the prefix is up to you) |
| `/chat/_matrix/media/*` | legacy media paths: upload and config (download only with `media.allow_unauthenticated_download`); authenticated downloads use `/chat/_matrix/client/v1/media/*` |
| `/chat/_fcs/v1/*` | extensions: SSO callback, server info, agent catalogue, people's AI provider and connection settings |
| `/chat/_fcs/admin/v1/*` | admin API (see [Server administration](#server-administration)) |
| `/_matrix/key/*` | this server's signing keys (not with `federation.mode=disabled`) |
| `/_matrix/federation/*` | Server-Server API (not with `federation.mode=disabled`) |
| `/_fcs/metrics` | Prometheus metrics, only with `metrics.enabled` |

Matrix requires the well-known, key and federation paths at the domain root, so
only the client API and the `_fcs` extensions take the prefix. The server starts and stops with the host
app's lifespan. Matrix routes have their own error handlers and CORS settings, so
the host app's middleware choices don't change the Matrix wire format.

## Login with a password

`FCS_AUTH__PASSWORD_LOGIN=true` turns on user name and password sign-in
(`m.login.password`). Accounts come from `fcs user add NAME [--admin]`, the admin
API and console, or, with `FCS_AUTH__REGISTRATION=open`, sign-up on the login
page. It works on its own or next to GitLab. Details, including the lockout after
repeated failures, are in [`docs/authentication.md`](docs/authentication.md).

## Login with GitLab

```python
Settings(
    ...,
    auth={
        "gitlab": {
            "issuer": "https://gitlab.corp.example",
            "client_id": "...",
            "client_secret_file": "/secrets/gitlab-client-secret",
            "allowed_groups": ["eng"],  # who may log in (subgroups included)
            "admin_groups": ["eng/chat-admins"],
        },
        "sso_redirect_allowlist": ["https://chat.eng.corp.example/*"],
    },
)
```

Create the GitLab application with the scopes `openid profile email` and the
redirect URI `https://<host>/chat/_fcs/v1/sso/callback`. Clients use the standard
Matrix SSO flow (`m.login.sso`, then `m.login.token`). Membership in an allowed
group is read from the ID token's `groups_direct` claim (set
`include_inherited_groups` to also count memberships inherited from parent groups).

## LLM agents

Install `fast-chat-server[agents]`, then define agents next to your app:

```python
from pydantic_ai import RunContext
from fast_chat_server.agents import AgentContext, MatrixAgent, on

helpdesk = MatrixAgent(
    localpart="helpdesk",  # becomes @helpdesk:eng.corp.example
    display_name="Helpdesk",
    model="anthropic:claude-sonnet-5-5",  # any Pydantic AI model (this one needs pydantic-ai's anthropic extra)
    instructions="You are the IT helpdesk for Engineering. Be brief.",
    triggers=[on.mention(), on.direct_message(), on.command("!ticket")],
    deps_factory=lambda ctx: TicketService(),  # your own dependencies → ctx.deps.app
)


@helpdesk.tool
async def ticket_status(ctx: RunContext[AgentContext[TicketService]], ticket_id: int) -> str:
    """Look up a ticket's status."""
    return await ctx.deps.app.status(ticket_id, asked_by=ctx.deps.sender)


@helpdesk.tool(requires_approval=True)  # someone with power level ≥ 50 must approve
async def close_ticket(ctx: RunContext[AgentContext[TicketService]], ticket_id: int) -> str:
    """Close a ticket."""
    return await ctx.deps.app.close(ticket_id)


matrix.agents.register(helpdesk)  # before the app starts (before or after install())
```

- Invite the agent to a room, or start a direct chat with it. It joins on its own.
- It answers when its trigger matches: a mention, any message in a direct chat, a
  command prefix, every message (`on.message()`) or a custom event
  (`on.event(type, predicate)`). In group rooms it replies in a thread.
- The model sees the room's (or thread's) recent messages as conversation history,
  with each person's name in front of their message.
- `ctx.deps` is an `AgentContext`: `sender`, `event`, `room` (send messages, read
  state and members), `run_id`, and `app`, your dependencies.
- Tools marked `requires_approval=True` pause the run. The agent posts a notice and
  resumes when someone with enough power reacts ✅ (or ❌ to deny), or replies
  "approve" or "deny". The requester may always deny. Pending approvals are stored
  in the database, so they survive restarts.
- Every run is recorded in the `agent_runs` table, including token usage. Agent
  messages carry an `fcs.agent` field (`run_id`, `status`, `model`) for frontends.
  `GET /chat/_fcs/v1/agents` lists the agents with their triggers and tools.
- **Who pays for the tokens.** By default every agent runs on the model it was
  registered with, on your key. With `agents.credentials="user"` (or
  `MatrixAgent(credentials="user")` for one agent), agents run on the provider and
  model each person sets up in their profile instead: OpenAI, or an
  OpenAI-compatible server you allow, such as Ollama. Their API keys are stored
  encrypted, and people without a provider are asked to set one up. See
  [`docs/agents.md`](docs/agents.md#peoples-own-providers).
- **Acting as the person who asks.** List company services (self-hosted GitLab,
  Jira, Confluence, or anything that takes a token) in `agents.connections`;
  people connect their own accounts with a personal access token, and your tools
  call `await ctx.deps.connection("jira")` for an HTTP client with the asker's
  token. Tool calls that act as someone need their own approval. See
  [`docs/agents.md`](docs/agents.md#connections-to-company-services), the
  [guide to writing such tools](docs/company-tools.md), and example GitLab, Jira
  and Confluence tools in [`examples/company_tools`](examples/company_tools).
- Test agents without an LLM using Pydantic AI's `TestModel` or `FunctionModel`
  and `fast_chat_server.testing.harness.TestHomeserver(agents=[...])`, as in
  `tests/integration/test_agents.py`.

## Running standalone

```bash
pip install 'fast-chat-server[server]'
export FCS_SERVER_NAME=eng.corp.example
export FCS_DATABASE_URL=sqlite+aiosqlite:///./fcs.db
export FCS_SIGNING_KEY_PATH=./signing.key
export FCS_AUTH__PASSWORD_LOGIN=true
fcs user add admin --admin
fcs run --host 0.0.0.0 --port 8008
```

`fcs run` also serves the web client at `/` (turn it off with
`FCS_WEB_CLIENT=false`). Behind a reverse proxy with TLS, set
`FCS_PUBLIC_BASEURL=https://chat.example.com`.

Extras add optional parts: `server` (uvicorn, for `fcs run`), `postgres`,
`redis`, `s3` (media in S3 or Ceph, MinIO and other S3-compatible stores),
`agents` (Pydantic AI), `metrics`, `tracing`, `testing` (the mock GitLab and
`TestHomeserver`), and `all`. For example
`pip install 'fast-chat-server[server,postgres,redis]'`.

Other commands: `fcs user` manages password users (`add`, `passwd`, `admin`,
`no-admin`), `fcs media` moves media into S3, checks the store and removes
old copies of other servers' media (`copy-from-local`, `check`,
`purge-remote`), `fcs migrate` applies database migrations (they also run at
startup unless `FCS_AUTO_MIGRATE=false`), `fcs gen-key` creates a signing key,
`fcs retire-key` prints the `old_verify_keys` entry for a key being replaced,
and `fcs mock-oidc` runs a fake GitLab for development.

## Configuration

All settings can be passed to `Settings(...)` or set as `FCS_*` environment
variables. Nested settings use `__`, for example `FCS_FEDERATION__MODE=open`.
See `src/fast_chat_server/settings.py` for the full list.

| Setting | Default | Notes |
|---|---|---|
| `server_name` | (required) | the domain in user IDs, e.g. `@alice:eng.corp.example` |
| `public_baseurl` | `https://<server_name><prefix>` | the client base URL in `.well-known` |
| `database_url` | `sqlite+aiosqlite:///./fcs.db` | or `postgresql+asyncpg://...` |
| `redis_url` | unset | Redis or Dragonfly. Without it, everything runs in-process |
| `signing_key_path` / `signing_key` | ephemeral key, with a warning | always set this in production |
| `federation.mode` | `allowlist` | `allowlist`, `open` or `disabled` |
| `federation.allowlist` | `[]` | other department servers |
| `federation.servers` | `{}` | static routes, server name → base URL (skips discovery) |
| `federation.public_host` | `<server_name>:443` | served as `m.server` in `/.well-known/matrix/server` |
| `cors.allow_origins` | `["*"]` | narrow this to your frontends' origins |
| `encryption` | `disabled` | no end-to-end encrypted rooms in v1 |
| `metrics.enabled` | `false` | Prometheus endpoint (needs the `metrics` extra) |
| `metrics.path` / `metrics.bearer_token` | `/_fcs/metrics` / unset | on the host app's root; set a token or keep it off the internet |
| `tracing.enabled` | `false` | OpenTelemetry spans (needs the `tracing` extra) |
| `tracing.exporter` | `global` | `global` (the host's provider), `otlp` or `console` |
| `tracing.agent_content` | `false` | put prompts and model replies on agent spans |

## Federation between departments

Each department runs its own server. With `federation.mode="allowlist"` (the
default) a server only talks to the servers in `federation.allowlist`:

```python
Settings(
    server_name="eng.corp.example",
    federation={
        "allowlist": ["sales.corp.example", "hr.corp.example"],
        # Optional: skip discovery for servers you know the address of.
        "servers": {"sales.corp.example": "https://matrix.sales.corp.example"},
    },
)
```

Other servers are found through `federation.servers`, then
`https://<name>/.well-known/matrix/server`, then `https://<name>:8448`. Users
invite and join across servers with the normal client API (`#room:sales.corp.example`
aliases work too). Events to a server that is down are kept and delivered, in
order, once it is back, even across restarts. Images and files posted on another
server are fetched from it when someone opens them, and kept until nobody has
viewed them for `media.remote_cache_days` (see [`docs/media.md`](docs/media.md#media-across-servers)).

`fast_chat_server.testing.harness.FederationNetwork` runs several servers in one
process for tests, including partitions between them (see
`tests/integration/test_federation.py`).

## Metrics and tracing

Install `fast-chat-server[metrics,tracing]` (both are in `all`) and set
`FCS_METRICS__ENABLED=true` and/or `FCS_TRACING__ENABLED=true`.

**Prometheus** scrapes `GET /_fcs/metrics` (with `Authorization: Bearer <token>`
if `metrics.bearer_token` is set). Routes are labelled by template, never by
room or user ID. Main series:

| Metric | Labels |
|---|---|
| `fcs_info` | `server_name`, `version` (always 1) |
| `fcs_http_requests_total` | `api` (client, federation, media, admin...), `method`, `route`, `status` |
| `fcs_http_request_duration_seconds` | `api`, `method`, `route` |
| `fcs_http_requests_in_flight` | `api` (open `/sync` long-polls included) |
| `fcs_events_persisted_total` | `source` (local, federation, backfill), `type` |
| `fcs_federation_outgoing_requests_total` | `destination`, `endpoint`, `result` |
| `fcs_federation_outgoing_request_duration_seconds` | `destination`, `endpoint` |
| `fcs_federation_pdus_received_total` | `origin`, `result` (accepted, rejected) |
| `fcs_federation_pdus_sent_total`, `fcs_federation_edus_sent_total` | `destination` |
| `fcs_federation_destination_backing_off` | `destination` (1 while deliveries fail) |
| `fcs_agent_runs_total`, `fcs_agent_run_duration_seconds`, `fcs_agent_tokens_total` | `agent`, plus `status` on runs and `kind` on tokens |
| `fcs_agent_approval_requests_total` | `agent` (runs that paused for a human's approval) |

With several worker processes, set `PROMETHEUS_MULTIPROC_DIR` to a shared,
empty directory: every worker then serves the totals of all of them.

See [`docs/observability.md`](docs/observability.md) for every series, scrape
config and alert examples.

**OpenTelemetry**: with `tracing.exporter=global` (the default) spans go to the
tracer provider the host app set up, so they join the host's own traces. Use
`otlp` to have the server send them itself (configured by the standard
`OTEL_EXPORTER_OTLP_*` variables), or call
`matrix.tracing.use_provider(provider)`. You get a span per request, per
outgoing federation request, per incoming PDU and per `/sync`, plus Pydantic
AI's spans for each agent run (model calls, tool calls). Trace context is sent
along with federation requests, so a message can be followed from one
department's server into the next. Prompts and replies stay out of spans unless
`tracing.agent_content` is on.

## Server administration

Server admins use the admin API at `{prefix}/_fcs/admin/v1` with their normal
access token, or the **Server admin** pages of the bundled web client. GitLab
users are admins when they are in one of `auth.gitlab.admin_groups` (checked at
each sign-in); password users when made admins with `fcs user add --admin`,
`fcs user admin` or the API. Every change is recorded in an audit log.

| Endpoint | What it does |
| --- | --- |
| `GET /server` | Version, backends, counts of users, rooms, events, media, failing federation links |
| `GET /users?search=&deactivated=` | Local users (paged with `limit` and `from`) |
| `POST /users` | Create a password user |
| `GET /users/{user_id}` | Devices, GitLab identity, rooms, the AI provider and connections they set up (never keys or tokens) |
| `POST /users/{user_id}/password`, `/admin` | Set a password; grant or remove admin rights |
| `DELETE /users/{user_id}/llm` | Remove the AI provider and API key they set up |
| `DELETE /users/{user_id}/connections/{service_id}` | Remove their connection (and token) to a company service |
| `POST /users/{user_id}/deactivate` | Revoke all tokens, leave all rooms (`{"leave_rooms": false}` to keep them); signing in again is refused even if GitLab allows it |
| `POST /users/{user_id}/reactivate` | Allow signing in again |
| `POST /users/{user_id}/logout` | Revoke every token of the user |
| `GET /rooms?search=` | Rooms with name, alias, members and block status |
| `GET /rooms/{room_id}` | Members, aliases, full current state |
| `POST /rooms/{room_id}/shutdown` | Every local member leaves, aliases and directory entry are removed, and local users can no longer join or be invited (`{"reason": "..."}`) |
| `POST /rooms/{room_id}/unblock` | Lift the block (nobody is rejoined) |
| `GET /media?user_id=&quarantined=` | Uploaded media |
| `POST /media/{media_id}/quarantine`, `/unquarantine` | Hide or restore a file |
| `DELETE /media/{media_id}` | Delete the file |
| `GET /media/remote`, `POST /media/remote/purge` | Copies of other servers' media: list, quarantine, delete, expire |
| `GET /federation/destinations` | Per-server delivery status: failures, backoff, stream lag |
| `POST /federation/destinations/{server}/retry` | Retry a server now instead of waiting for the backoff |
| `GET /audit?target=` | Who changed what, newest first |

A change to a GitLab user's admin rights lasts until their next sign-in, when
their groups decide again. A shutdown only affects this server's users: members
on other servers stay in the room. Every endpoint is in [`docs/admin.md`](docs/admin.md).

## Known limitations of the prototype

The [roadmap](docs/ROADMAP.md) has the full list, with priorities.

- Federation: history from before you joined a room on another server is
  fetched when you paginate back in `/messages`. Gaps in the middle of a
  timeline (after a long partition) aren't filled, and backfilled events are
  checked against their auth events only. No notary key servers, no SRV
  lookups, no presence, to-device or device-list EDUs. Rooms of versions 1 and 2
  can't be joined over federation.
- History visibility is always treated as `shared`. Presence is always offline.
  Push rules are a stub. Thumbnails return the original image. No to-device
  messages, lazy-loading of members, or end-to-end encryption.
- Typing notifications and agent jobs live in the process that handles them. With
  several workers, typing is per worker, and a room's agent jobs are ordered per
  worker only.
- GitLab group membership is checked at login, not when tokens are refreshed.
- `docker-compose.yml` has been run end to end (SSO login, rooms, messages) with
  Redis standing in for Dragonfly. CI runs the test suite against the Dragonfly
  image, but the compose file itself hasn't been run end to end with it.

## Development

```bash
uv sync --all-extras
uv run pytest                    # SQLite + in-memory bus
uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy
```

To also run every database and bus test against real services:

```bash
export FCS_TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/fcs_test
export FCS_TEST_REDIS_URL=redis://localhost:6379/0      # Redis or Dragonfly
uv run pytest
```

The Postgres test database is wiped before each test, and the Redis database
index flushed, so use dedicated ones. CI runs SQLite with the in-memory bus
(Python 3.11 and 3.13) and with Redis, and Postgres with the in-memory bus,
Redis and Dragonfly.

To create a migration after changing `storage/models.py`:

```bash
FCS_DATABASE_URL=sqlite+aiosqlite:///./dev.db uv run alembic upgrade head
FCS_DATABASE_URL=sqlite+aiosqlite:///./dev.db uv run alembic revision --autogenerate -m "..."
```

`tests/unit/storage` fails if the migrations and the models drift apart.
