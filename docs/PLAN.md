# fast-chat-server — Design & Implementation Plan

A Matrix homeserver packaged as a mountable FastAPI sub-application, aimed at
small deployments (departments inside a large company), with SQLite/Postgres
storage, optional Redis/Dragonfly, and a first-class API for defining LLM agents
on top of Pydantic AI.

---

## 1. Goals and non-goals

**Goals**
- Speak enough of the Matrix spec (Client-Server + Server-Server) that stock
  clients (Element Web/Desktop) work and department servers federate with each
  other.
- Ship as a library: `pip install fast-chat-server`, then mount into an existing
  FastAPI app, or run standalone with one command.
- One codebase for SQLite (single-node, zero-ops) and Postgres (multi-worker).
- Redis/Dragonfly is optional. Every feature works without it; it adds
  multi-worker fan-out, shared caches, and distributed rate limiting.
- LLM agents are normal Matrix users backed by Pydantic AI, defined in a few lines
  of Python.

**Non-goals (at least for v1)**
- Open federation with the public Matrix network at scale (it should work, but
  the default is an allowlist).
- Spaces hierarchy, threads aggregation, push gateways, 3PID (email/phone)
  binding, identity servers, VoIP TURN, the room directory across federation.
- Thousands of users per server. Target: 10–2,000 users and up to about 50
  federated peers.

---

## 2. The main architectural constraint: mounting vs. Matrix URL rules

Matrix fixes some paths at the root of the server name:

| Path | Who calls it | Can it live under a prefix? |
|---|---|---|
| `/.well-known/matrix/client` | Clients | **No**. Must be at `https://<server_name>/` |
| `/.well-known/matrix/server` | Remote servers | **No** |
| `/_matrix/client/...` | Clients | **Yes**. `.well-known/matrix/client` → `m.homeserver.base_url` may contain a path |
| `/_matrix/federation/...`, `/_matrix/key/...` | Remote servers | **No**. Discovery yields only `host:port` |
| `/_matrix/media/...`, `/_matrix/client/v1/media/...` | Clients, servers | Federation media: no |

So "mount at `/chat`" is not enough on its own for federation. Provide two
integration modes:

```python
from fastapi import FastAPI
from fast_chat_server import MatrixServer, Settings

host = FastAPI()
matrix = MatrixServer(Settings(server_name="eng.corp.example", database_url="postgresql+asyncpg://..."))

# Mode A (recommended): one call that wires everything correctly
matrix.install(host, client_prefix="/chat")
#   - mounts the C-S API sub-app at /chat/_matrix/client
#   - registers /.well-known/matrix/* on the host root
#   - registers /_matrix/federation, /_matrix/key, federation media on the host root
#   - hooks into host lifespan (DB pool, background workers, agent runtime)

# Mode B: plain sub-app (client API only, or federation behind a reverse proxy rewrite)
host.mount("/chat", matrix.asgi_app)
```

`install()` also returns the background-task handle so it can be combined with the
host app's own `lifespan`. For FastAPI ≥0.115 we merge lifespans explicitly
rather than relying on deprecated `on_event`.

**Isolation rules for a sub-app:**
- Its own exception handlers that emit Matrix error JSON (`{"errcode": "M_...", "error": "..."}`),
  so host handlers don't change the wire format.
- Its own CORS settings (Matrix requires permissive CORS on `/_matrix/client`).
- No global state. Everything hangs off the `MatrixServer` instance, so tests can
  run two homeservers in one process to exercise federation.

---

## 3. Package layout

```
src/fast_chat_server/
  __init__.py              # MatrixServer, Settings, public API
  settings.py              # pydantic-settings; env prefix FCS_
  app.py                   # builds sub-apps, install(), lifespan
  errors.py                # MatrixError + errcodes + handlers

  api/
    client/                # /_matrix/client/v3, v1
      auth.py              # login, logout, register, refresh, whoami, UIA
      sync.py              # /sync (long-poll), later: simplified sliding sync
      rooms.py             # createRoom, join, invite, leave, kick, ban, state, send, messages, context
      profile.py, presence.py, typing.py, receipts.py, account_data.py
      keys.py              # E2EE relay: device keys, OTKs, claim, query, changes, backup (v2)
      to_device.py, devices.py, directory.py, user_directory.py, capabilities.py, versions.py
    federation/            # /_matrix/federation/v1, v2
      transactions.py      # PUT /send/{txnId}
      joins.py             # make_join / send_join / make_leave / send_leave / invite
      queries.py           # profile, directory, user/devices, keys/claim, keys/query
      backfill.py          # backfill, get_missing_events, state, state_ids, event
    keys.py                # /_matrix/key/v2/server, /query (notary, optional)
    media.py               # authenticated media (client v1 + federation v1)
    well_known.py

  core/                    # protocol logic, no HTTP and no SQL
    canonical_json.py
    signing.py             # ed25519 (pynacl / cryptography), key rotation
    hashing.py             # content hash, reference hash, redaction algorithm
    events.py              # pydantic models for PDUs per room version
    room_versions.py       # v10, v11 (default), maybe v12 when stable
    auth_rules.py          # event authorization per room version
    state_res.py           # state resolution v2
    ids.py                 # user/room/event id parsing and validation
    power_levels.py

  services/                # orchestration; depends on core + storage + bus
    event_pipeline.py      # persist → auth check → state update → notify → federate
    room_service.py, membership.py, sync_service.py, device_service.py
    federation_sender.py   # per-destination outbound queues, retries, backoff
    federation_client.py   # signed httpx requests, server discovery, key fetching
    media_service.py
    auth/                  # pluggable: Password, OIDC/SSO, HostApp (delegate to host auth)

  storage/
    base.py                # repository protocols
    models.py              # SQLAlchemy 2.0 ORM
    repositories/          # events, state, rooms, users, devices, keys, media, txns...
    migrations/            # Alembic, dialect-aware
    dialects.py            # SQLite/Postgres differences behind one interface

  bus/                     # notifications, caches, locks
    base.py                # Notifier, Cache, Lock, RateLimiter protocols
    memory.py              # in-process implementations (default)
    redis.py               # redis.asyncio implementations (Redis or Dragonfly)

  media_store/             # local filesystem (default), S3-compatible (optional)

  agents/                  # Pydantic AI integration (section 7)
    __init__.py            # MatrixAgent, triggers, AgentContext
    runtime.py, history.py, triggers.py, streaming.py, approvals.py, tools.py

  cli.py                   # `fcs run`, `fcs migrate`, `fcs create-user`, `fcs gen-keys`
tests/
  unit/  integration/  federation/  complement/
```

The layering rule is `api → services → (core, storage, bus)`. `core` is pure,
synchronous where possible, and has no I/O, which makes the hard parts (auth
rules, state resolution, hashing) testable against the spec's own vectors.

---

## 4. Storage design (SQLite + Postgres)

**Stack:** SQLAlchemy 2.0 async + Alembic; drivers `aiosqlite` and `asyncpg`.

**Core tables (abbreviated)**
- `events` (event_id PK, room_id, type, state_key nullable, sender, origin_server_ts,
  depth, `stream_ordering` BIGINT unique, `json` text/JSONB, rejected_reason, outlier bool)
- `event_edges` (event_id, prev_event_id), `event_auth` (event_id, auth_event_id)
- `room_forward_extremities` (room_id, event_id)
- `state_groups` + `state_group_edges` + `state_groups_state` (delta-compressed
  state snapshots, as in Synapse but simpler). At this scale a full snapshot per
  state-changing event with periodic compaction is also fine; start simple behind
  the repository interface.
- `current_state_events` (room_id, type, state_key → event_id)
- `room_memberships` (denormalized for sync and joined-members queries)
- `rooms`, `room_aliases`, `users`, `access_tokens`, `refresh_tokens`, `devices`
- `device_keys`, `one_time_keys`, `fallback_keys`, `cross_signing_keys`,
  `device_lists_stream`, `to_device_inbox`, `key_backup_*`
- `receipts`, `account_data`, `room_account_data`, `typing` (memory/redis only, not SQL)
- `server_signing_keys` (own), `server_keys_cache` (remote, with `valid_until_ts`)
- `federation_outbox` (destination, txn payload, attempts, next_retry_at)
- `federation_inbound_txns` (origin, txn_id) for idempotency
- `media` (media_id, origin, content_type, size, sha256, quarantined, uploader)

**Stream positions.** `/sync` tokens are composite (`s{events}_{receipts}_{typing}_{todevice}_{devicelists}_...`).
Each stream is a monotonically increasing integer:
- Postgres: sequences. Safe with multiple workers.
- SQLite: a single writer (see below), so `MAX()+1` inside the write transaction is fine.

**SQLite specifics**
- WAL mode, `busy_timeout`, `foreign_keys=ON`, `synchronous=NORMAL`.
- One writer: route all writes through a single `asyncio` write queue/connection,
  and use a read pool for queries. This avoids `database is locked` errors and is
  plenty for a department.
- SQLite mode = single process (one uvicorn worker). Enforce this at startup.
- JSON stored as TEXT; JSON queries are avoided in hot paths (denormalize what is filtered on).

**Postgres specifics**
- JSONB for event content, `LISTEN/NOTIFY` as a zero-dependency multi-worker
  notifier when Redis isn't present (nice middle ground).
- Advisory locks for per-room event-persistence serialization.

**Dialect abstraction.** Keep it narrow: upsert (`ON CONFLICT` is supported by
both through SQLAlchemy dialect `insert`), sequence/stream allocation, locking,
and JSON column type. Everything else is plain SQLAlchemy Core.

---

## 5. Redis / Dragonfly (optional)

One `bus` interface, three backends:

| Capability | In-memory (default) | Postgres-only | Redis/Dragonfly |
|---|---|---|---|
| Wake `/sync` long-polls on new data | `asyncio.Condition` | `LISTEN/NOTIFY` | Pub/Sub |
| Typing notifications, presence | dict + TTL | dict (single worker) | keys with TTL |
| Hot caches (room state, server keys, profiles) | LRU | LRU per worker + invalidation via NOTIFY | shared cache + invalidation via pub/sub |
| Rate limiting | token bucket in memory | per worker | `INCR`/Lua sliding window |
| Distributed locks (per-room persist, federation sender ownership) | `asyncio.Lock` | advisory locks | `SET NX PX` locks |
| Agent job queue | `asyncio.Queue` | table + `SKIP LOCKED` | Redis Streams (consumer groups) |

Use `redis.asyncio` only, and stick to commands Dragonfly supports (no RedisJSON
or modules). Selected by `FCS_REDIS_URL`; when unset, the server picks the best
non-Redis option for the configured database.

---

## 6. Matrix protocol scope and phasing

Target spec version **v1.12+**, default room version **11**.

### Phase 0: Foundations (1–2 weeks)
- Project scaffolding, settings, `MatrixServer.install()`, error handling, lifespan.
- Storage layer + Alembic for both dialects; CI matrix runs both.
- `core`: canonical JSON, ed25519 signing, content/reference hashing, redaction,
  ID validation. Test against spec examples.
- `/_matrix/client/versions`, `/.well-known/*`, `/_matrix/key/v2/server`.

### Phase 1: A usable single server (3–4 weeks)
- Register/login (`m.login.password`), access + refresh tokens, devices, whoami, logout.
- Pluggable auth: **OIDC** (via the spec's OAuth 2.0 auth / MSC3861 direction, or
  `m.login.sso` fallback) and a **HostAppAuthProvider** that trusts the host
  FastAPI app's existing auth (the key enterprise feature).
- createRoom, join/leave/invite/kick/ban, state, send, redact, `/messages`,
  `/context`, `/event`, room aliases, profile, typing, read receipts, account data.
- Event pipeline + auth rules for room version 10/11 (no state res yet. A single
  server always has a linear history).
- `/sync` v3 with long-polling, filters (basic), lazy-loading members.
- Media upload/download/thumbnail (authenticated media endpoints).
- E2EE **relay** endpoints: keys upload/query/claim/changes, to-device, cross-signing,
  key backup. The server never decrypts; this is needed so Element works with
  encrypted rooms.
- **Milestone:** Element Web works end to end on one server with SQLite.

### Phase 2: Federation (4–6 weeks, the hardest part)
- Server discovery (well-known, SRV, port 8448 rules), signed request auth
  (`X-Matrix` header), key fetching + caching + optional notary.
- Inbound `/send` transactions: PDU validation (signatures, hashes, auth against
  auth_events, against state before the event, against current state) and soft-fail.
- Outbound per-destination sender with backoff and catch-up.
- Join/leave/invite handshakes (`make_join`/`send_join`, v2 invites), `get_missing_events`,
  backfill, `state_ids`.
- **State resolution v2.** This is the biggest correctness risk. Implement it in
  `core/state_res.py` with property tests and Complement coverage.
- EDUs: typing, receipts, presence (optional), device list updates, to-device.
- Federation policy: `federation_allowlist` (default on), optional mTLS between
  department servers, per-server rate limits.
- **Milestone:** two instances (one SQLite, one Postgres) federate, and the
  relevant Complement tests pass.

### Phase 3: Agents (2–3 weeks, can start in parallel with Phase 2)
See section 7.

### Phase 4: Hardening and scale (ongoing)
- Redis backend, multi-worker Postgres deployments, metrics (Prometheus), OpenTelemetry.
- Admin API (`/_fcs/admin/v1`: users, rooms, media quarantine, federation status).
- **Simplified Sliding Sync** (MSC4186). This is required by Element X mobile
  clients, so it should be on the roadmap if mobile matters.
- Retention policies, data export (compliance matters in enterprises), room
  upgrades, push rules + a push gateway integration.

### Conformance testing
- **Complement** (Matrix's black-box integration suite, Go/Docker): ship a
  `Dockerfile.complement` and run a curated allowlist of tests in CI, growing it
  over time.
- Unit tests for `core` against spec test vectors; Hypothesis property tests for
  state resolution (order independence, idempotence).
- In-process federation tests: two `MatrixServer` instances wired with an httpx
  `ASGITransport` that routes by server name, so no network or Docker is needed.

---

## 7. LLM agents with Pydantic AI

### 7.1 Model
- An agent **is a Matrix user** on the local server (e.g. `@helpdesk:eng.corp.example`),
  managed by the server (an exclusive namespace like an appservice, with no password
  login). Agents therefore work in federated rooms, DMs, and with any client for free.
- Agents are triggered by events from the event pipeline (in-process, no HTTP
  round trip), and they act through a narrow `RoomHandle` API that writes through
  the same pipeline.
- **E2EE caveat:** agents can't read encrypted rooms unless they run a crypto
  client (Olm/Megolm, e.g. via `vodozemac` Python bindings). v1: agents decline
  invites to encrypted rooms (or the admin creates agent rooms unencrypted). v2:
  optional E2EE-capable agent devices.

### 7.2 Developer interface (target API)

```python
from pydantic import BaseModel
from pydantic_ai import RunContext
from fast_chat_server.agents import MatrixAgent, AgentContext, on

class Deps(BaseModel):            # host-app dependencies (DB session, HTTP clients, ...)
    tickets: "TicketService"

helpdesk = MatrixAgent(
    localpart="helpdesk",
    display_name="Helpdesk",
    avatar="mxc://...",
    model="anthropic:claude-sonnet-5-5",           # any pydantic-ai model string or Model instance
    instructions="You are the IT helpdesk for the Engineering department...",
    deps_factory=lambda ctx: Deps(tickets=get_ticket_service()),
    triggers=[on.mention(), on.direct_message(), on.command("!ticket")],
    history=on.history(max_events=40, include_threads=True),
    reply_mode="thread",                            # "thread" | "reply" | "message"
    stream=True,                                    # progressive edits via m.replace
    allowed_rooms=None,                             # or a predicate / list of room ids
    rate_limit="20/minute per room",
)

@helpdesk.tool
async def lookup_ticket(ctx: RunContext[AgentContext[Deps]], ticket_id: str) -> str:
    """Look up an internal ticket by ID."""
    return await ctx.deps.app.tickets.get(ticket_id)

@helpdesk.tool(requires_approval=True)             # human-in-the-loop
async def close_ticket(ctx: RunContext[AgentContext[Deps]], ticket_id: str) -> str:
    await ctx.deps.app.tickets.close(ticket_id, by=ctx.deps.sender)
    return "closed"

matrix.agents.register(helpdesk)
```

Design notes:
- `MatrixAgent` **wraps** a `pydantic_ai.Agent` and doesn't hide it.
  `helpdesk.agent` exposes the underlying agent, and `MatrixAgent.from_agent(existing_agent, ...)`
  adopts one that already exists, so teams can reuse agents, toolsets, MCP servers,
  and evals they already have.
- `AgentContext[DepsT]` is the pydantic-ai `deps` object: `room` (a `RoomHandle`
  for sending, reacting, reading state and history), `event` (the trigger),
  `sender` (user id + profile), `server` (a read-only facade), and `app` (the user's deps).
- Built-in toolsets that can be opted into: `RoomTools` (search room history,
  list members, fetch an event), `UserDirectoryTools`, and MCP servers through
  pydantic-ai's toolset support.
- Structured output (`output_type=`) is supported. The agent decides how to
  render it (e.g. a Pydantic model → formatted HTML body + `m.text` fallback).

### 7.3 Runtime
1. Event pipeline emits `EventPersisted` → `AgentDispatcher` evaluates triggers
   cheaply (no LLM call) for agents that are members of the room.
2. A matched trigger enqueues a job (`bus` queue) keyed by `(agent, room)`. Jobs
   are serialized **per room** to keep conversations coherent, and run in parallel
   across rooms with a global concurrency cap.
3. Worker builds history: Matrix events → pydantic-ai `ModelMessage`s
   (`history.py`). Other users' messages become user parts prefixed with the
   display name, the agent's own messages become model responses, and tool
   calls/results are persisted (as hidden `fcs.agent.run` state or a side table)
   so multi-turn tool context survives restarts.
4. Run with `agent.run_stream()` / `iter()`. Send an initial message, then edit it
   with `m.replace` at most every N ms. Show a typing indicator while running.
5. **Approvals:** tools with `requires_approval=True` produce pydantic-ai
   deferred tool requests. The runtime posts an approval prompt and waits for a
   reaction or reply from an authorized user (power level ≥ configurable), then
   resumes the run with the deferred tool results. Pending approvals are
   persisted so they survive restarts.
6. **Observability and cost:** record `usage()` per run (tokens, model, room,
   requester) in an `agent_runs` table; Logfire/OpenTelemetry instrumentation
   comes through pydantic-ai. Per-agent and per-room budgets.
7. **Safety:** messages from remote (federated) users can be excluded or
   restricted per agent (`trust_remote_users=False` by default); tools receive the
   verified sender so they can enforce authorization; agents never see content
   from rooms they aren't joined to.

### 7.4 Testing agents
- `fast_chat_server.agents.testing` gives an in-memory homeserver fixture plus
  pydantic-ai `TestModel`/`FunctionModel`, so developers can write:
  `await harness.say("@helpdesk what's ticket 42?")` → assert reply/tool calls.

---

## 8. Configuration (pydantic-settings)

```env
FCS_SERVER_NAME=eng.corp.example
FCS_PUBLIC_BASEURL=https://eng.corp.example/chat
FCS_DATABASE_URL=sqlite+aiosqlite:///./fcs.db        # or postgresql+asyncpg://...
FCS_REDIS_URL=redis://dragonfly:6379/0               # optional
FCS_SIGNING_KEY_PATH=/secrets/signing.key
FCS_FEDERATION__MODE=allowlist                        # allowlist | open | disabled
FCS_FEDERATION__ALLOWLIST=["sales.corp.example","hr.corp.example"]
FCS_REGISTRATION__ENABLED=false
FCS_AUTH__PROVIDER=oidc                               # password | oidc | host
FCS_MEDIA__STORE=file                                 # file | s3
FCS_MEDIA__MAX_UPLOAD_MB=50
```

Config can also be built in code (`Settings(...)`), which is the main path when
mounting into a host app.

---

## 9. Key dependencies

| Concern | Choice |
|---|---|
| Web | FastAPI, Starlette, uvicorn |
| Models/validation | Pydantic v2, pydantic-settings |
| DB | SQLAlchemy 2.0 async, Alembic, aiosqlite, asyncpg |
| Cache/bus | redis (`redis.asyncio`), works with Dragonfly |
| Crypto | `signedjson` + `canonicaljson` (matrix.org libs) or `pynacl` directly |
| HTTP client (federation) | httpx (HTTP/2), with custom resolver for `.well-known`/SRV |
| DNS SRV | dnspython |
| Agents | pydantic-ai (`pydantic-ai-slim` + chosen provider extras) |
| Media | Pillow (thumbnails), aiofiles; aioboto3 optional |
| Tooling | uv, ruff, mypy/pyright, pytest + pytest-asyncio, hypothesis, testcontainers |

Extras: `fast-chat-server[postgres]`, `[redis]`, `[agents]`, `[s3]`, `[oidc]`, `[all]`.

---

## 10. Risks and open questions

1. **State resolution and federation correctness.** This is where homeservers go
   wrong. Mitigate by isolating it in `core`, using spec vectors, Complement, and
   (optionally) differential testing against Synapse in CI.
2. **Root-path requirement for federation** (section 2). Confirm host apps can let us
   register `/.well-known/matrix/*` and `/_matrix/federation/*` at root, or that a
   reverse proxy will route them.
3. **Element X needs Sliding Sync.** Decide whether mobile support is in v1 scope.
4. **Auth integration.** What does the host app use today (OIDC/Entra ID, Okta,
   session cookies)? This decides whether `HostAppAuthProvider` or OIDC comes first.
5. **E2EE and agents.** Is unencrypted-by-default for internal rooms acceptable
   under company policy? If not, E2EE-capable agents move up the roadmap.
6. **Package name.** `fastchat` is taken on PyPI (LMSYS). Proposed distribution
   name: `fast-chat-server`, import name `fast_chat_server`.
7. **Data retention/compliance** (legal hold, export) is often a hard enterprise
   requirement. Confirm before Phase 4.

---

## 11. Suggested first milestones (concrete)

1. Repo scaffolding (uv, ruff, pytest, CI matrix SQLite × Postgres × {no redis, redis}).
2. `core/canonical_json`, `signing`, `hashing`, `redaction` with spec vectors.
3. Storage models + first Alembic migration; `MatrixServer.install()` with
   `/versions`, `/.well-known`, `/key/v2/server`.
4. Register/login/whoami + createRoom/send/sync. Log in with Element Web.
5. `agents` MVP: an echo-style agent with `TestModel`, mention trigger, threaded reply.
