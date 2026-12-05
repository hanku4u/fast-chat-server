# fast-chat-server — Design & Implementation Plan

A Matrix homeserver packaged as a mountable FastAPI sub-application, aimed at
small deployments (departments inside a large company), with SQLite/Postgres
storage, optional Redis/Dragonfly, and a first-class API for defining LLM agents
on top of Pydantic AI.

## Decisions log

| # | Question | Decision (2026-12-04) | Consequence in this plan |
|---|---|---|---|
| D1 | Can we own root paths on the host app? | **Yes** | `matrix.install(host)` (Mode A) is the supported integration; Mode B is a fallback only. |
| D2 | Element X / Sliding Sync? | **No.** Backend only; other teams build their own frontends | No first-party UI. The deliverable is a stable, documented Client-Server API plus SDK guidance (section 9). `/sync` v3 is the only sync API in v1. |
| D3 | Identity provider | **GitLab SSO** (OIDC) | GitLab is the only login method in v1; users are created on first login (section 8). |
| D4 | Unencrypted rooms by default? | **Yes** | E2EE key endpoints move out of Phase 1. Encryption is off by policy in v1, and agents work in every room. |
| D5 | Package name | `fast-chat-server` / `fast_chat_server` | — |
| D6 | One GitLab for all departments? | **Yes** | User IDs differ only by server name. Each server decides who may log in through configured **access groups** (`allowed_groups`), not by guessing a "primary" group. A person in several servers' access groups can have an account on each. |
| D7 | GitLab groups in the ID token? | **Yes** (`groups_direct`) | No extra GitLab API call at login. Subgroup membership comes through the userinfo call only if access groups need inheritance (config flag). |
| D8 | Frontend stack | **Vue.js + `matrix-js-sdk`** | `/sync` v3 is enough (D2 holds). The example client is a Vue 3 + Vite app using `matrix-js-sdk`. |

### Judgement calls made for the first prototype (to review)

| # | Call | Why |
|---|---|---|
| J1 | Phase 3 (agents) was built before Phase 2 (federation); Phase 2 followed on a branch built on Phase 3 | A usable single server with agents first, then federation. |
| J9 | State groups are stored as deltas with a full snapshot every 50 | Small storage, short lookups, no external state store. |
| J10 | A server is retried immediately when it contacts us; otherwise exponential backoff (5 s doubling to 1 h) | Fast recovery after a department server restarts. |
| J11 | SQLite tests use temporary files, not `:memory:` | In-memory SQLite shares one connection, so background tasks could disturb open transactions. |
| J2 | Room versions 10 and 11 can be created; 1–11 are understood | v11 is the current default everywhere. |
| J3 | Agents answer in a thread in group rooms and inline in direct chats (`reply_mode="auto"`) | Keeps busy rooms readable. Set `reply_mode` per agent to change it. |
| J4 | Tool approval needs power level 50 by default; the requester can always deny | Moderators approve risky actions; nobody can be forced into one. |
| J5 | Agents only answer users of their own server unless `trust_remote_users=True` | Safe default for when federation arrives. |
| J6 | Agent replies carry an `fcs.agent` content field; approvals carry `fcs.agent.approval_request` | Lets frontends style agent messages and draw approve/deny buttons. |
| J7 | Unauthenticated media downloads are off by default | The spec deprecates them; `matrix-js-sdk` uses authenticated media. |
| J8 | A refresh token reused after rotation revokes the whole device | Standard defence against stolen refresh tokens. |

---

## 1. Goals and non-goals

**Goals**
- **Backend only.** Implement enough of the Matrix spec (Client-Server and
  Server-Server) that other teams can build their own frontends with standard
  Matrix SDKs, and department servers federate with each other.
- A frontend-friendly contract: CORS per origin, OpenAPI docs, custom event
  types, a documented `/_fcs/v1` extension API, and example clients.
- Ship as a library: `pip install fast-chat-server`, then mount into an existing
  FastAPI app, or run standalone with one command.
- One codebase for SQLite (single-node, zero-ops) and Postgres (multi-worker).
- Redis/Dragonfly is optional. Every feature works without it; it adds
  multi-worker fan-out, shared caches, and distributed rate limiting.
- LLM agents are normal Matrix users backed by Pydantic AI, defined in a few lines
  of Python.

**Non-goals (at least for v1)**
- Any first-party frontend. Element Web is used only as a manual smoke-test client during development.
- Simplified Sliding Sync (MSC4186) and Element X support.
- End-to-end encryption (see D4; revisit in Phase 4).
- Password login and open registration (GitLab SSO only).
- Open federation with the public Matrix network at scale (it should work, but
  the default is an allowlist).
- Spaces hierarchy, threads aggregation, push gateways, 3PID (email/phone)
  binding, identity servers, VoIP TURN, the room directory across federation.
- Thousands of users per server. Target: 10–2,000 users and up to about 50
  federated peers.

---

## 2. The main architectural constraint: mounting vs. Matrix URL rules

> **Decided (D1):** the host app lets us register root paths, so `install()` is the
> supported mode.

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
matrix = MatrixServer(
    Settings(server_name="eng.corp.example", database_url="postgresql+asyncpg://...")
)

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
      keys.py              # E2EE relay (deferred, see D4)
      sso.py               # m.login.sso redirect, m.login.token
      to_device.py, devices.py, directory.py, user_directory.py, capabilities.py, versions.py
    federation/            # /_matrix/federation/v1, v2
      transactions.py      # PUT /send/{txnId}
      joins.py             # make_join / send_join / make_leave / send_leave / invite
      queries.py           # profile, directory, user/devices, keys/claim, keys/query
      backfill.py          # backfill, get_missing_events, state, state_ids, event
    keys.py                # /_matrix/key/v2/server, /query (notary, optional)
    media.py               # authenticated media (client v1 + federation v1)
    appservice.py          # Application Service API (/_matrix/app/v1 push to other teams' backends)
    fcs/                   # /_fcs/v1 extension API: agents, sso callback, directory, webhooks, admin, docs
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
    auth/                  # AuthProvider interface; GitLab OIDC (v1), HostApp/password later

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

### Phase 0: Foundations (1–2 weeks) ✅ done (2026-12-04)
- Project scaffolding, settings, `MatrixServer.install()`, error handling, lifespan.
- Storage layer + Alembic for both dialects; CI matrix runs both.
- `core`: canonical JSON, ed25519 signing, content/reference hashing, redaction,
  ID validation. Test against spec examples.
- `/_matrix/client/versions`, `/.well-known/*`, `/_matrix/key/v2/server`.

### Phase 1: A usable single server (3–4 weeks) ✅ prototype done (2026-12-04, branch `claude/phase-1-client-api`)
Done: SSO login, tokens and refresh, devices, rooms, membership, state, send,
redact, `/messages`, `/context`, aliases, profile, typing, receipts, account data,
filters, `/sync` with long-polling, authenticated media, `/_fcs/v1`, encryption
policy, and a `matrix-js-sdk` end-to-end test. Not yet: to-device messages,
lazy-loading members, history visibility other than `shared`, real thumbnails,
push rules and `matrix-nio` tests. The Vue example client is in `examples/vue-client`.

- **GitLab SSO login** (section 8): `m.login.sso` → GitLab OIDC → `m.login.token`;
  users created on first login; access + refresh tokens, devices, whoami, logout.
  Auth stays behind an `AuthProvider` interface, so a `HostAppAuthProvider` can
  come later.
- createRoom, join/leave/invite/kick/ban, state, send, redact, `/messages`,
  `/context`, `/event`, room aliases, profile, typing, read receipts, account data.
- Event pipeline + auth rules for room version 10/11 (no state res yet. A single
  server always has a linear history).
- `/sync` v3 with long-polling, filters (basic), lazy-loading members.
- Media upload/download/thumbnail (authenticated media endpoints).
- To-device messaging (generic; frontends can use it for signalling).
- Encryption policy: `encryption: disabled` rejects `m.room.encryption` state
  events with `M_FORBIDDEN`, so no room can become encrypted by accident (D4).
- CORS allowlist, OpenAPI for all endpoints, `/_fcs/v1` extension API (section 9).
- **Milestone:** scripted end-to-end tests with `matrix-js-sdk` (TypeScript) and
  `matrix-nio` (Python) pass on SQLite. A reference "minimal client" example
  exists for frontend teams. Element Web logs in and chats as a manual smoke test.

### Phase 2: Federation (4–6 weeks, the hardest part) ✅ prototype done (2026-12-04, branch `claude/phase-2-federation`)
Done: discovery (config, well-known, :8448), X-Matrix signing, key fetching and
caching, inbound PDU checks with soft failure, missing events and state,
state resolution v2 with state groups, durable per-destination sender, join,
leave, invite and reject handshakes, directory and profile queries, typing and
receipt EDUs, and backfill of history from before a join (on `/messages`,
2026-12-05). Tested with two in-process servers (SQLite and Postgres),
partitions, restarts, and two real processes over HTTP. Not yet: filling gaps
in the middle of a timeline, notary keys, SRV, presence/to-device/device-list EDUs, mTLS,
per-server rate limits, Complement.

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

### Phase 3: Agents (2–3 weeks, can start in parallel with Phase 2) ✅ MVP done (2026-12-04, branch `claude/phase-3-agents`)
See section 7. Done: `MatrixAgent`, triggers, history, reply modes, tools with
`AgentContext`, approvals by reaction or reply (persisted), run records with
usage, rate limits, and the agent catalogue. Not yet: streaming replies
(`m.replace` edits), the `on.history(...)` options, an admin view of runs, and
cross-worker job ordering. Phases 0, 1, 3 and 2 are on stacked branches, in that order, each built on
the previous one.

### Phase 4: Hardening and scale (ongoing)
- Redis backend, multi-worker Postgres deployments. ✅ Metrics (Prometheus) and
  OpenTelemetry tracing (2026-12-05).
- ✅ Admin API (`/_fcs/admin/v1`: users, rooms, media quarantine, federation status,
  audit log; 2026-12-05).
- *Deferred unless a frontend team needs it:* Simplified Sliding Sync (MSC4186),
  E2EE relay endpoints (keys upload/query/claim, cross-signing, key backup) and
  E2EE-capable agents.
- GitLab user lifecycle sync: deactivate users who are blocked in GitLab, and
  map GitLab group changes to room membership (via the GitLab API).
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
- **Encryption:** rooms are unencrypted by policy (D4), so agents can read every
  room they are in. If E2EE is enabled later, agents would need their own crypto
  client (e.g. `vodozemac` bindings); until then they decline invites to
  encrypted rooms that arrive over federation.
- **Agents for frontend teams:** `GET /_fcs/v1/agents` lists agents (user id,
  description, triggers, commands) so frontends can show an agent picker, and
  agent replies carry an `fcs.agent` content field (run id, model, status:
  `streaming|done|awaiting_approval|error`) so a UI can render them differently.
  Approval prompts are sent as a custom `fcs.agent.approval_request` event plus a
  plain-text fallback, so custom UIs can show real buttons.

### 7.2 Developer interface (target API)

```python
from pydantic import BaseModel
from pydantic_ai import RunContext
from fast_chat_server.agents import MatrixAgent, AgentContext, on


class Deps(BaseModel):  # host-app dependencies (DB session, HTTP clients, ...)
    tickets: "TicketService"


helpdesk = MatrixAgent(
    localpart="helpdesk",
    display_name="Helpdesk",
    avatar="mxc://...",
    model="anthropic:claude-sonnet-5-5",  # any pydantic-ai model string or Model instance
    instructions="You are the IT helpdesk for the Engineering department...",
    deps_factory=lambda ctx: Deps(tickets=get_ticket_service()),
    triggers=[on.mention(), on.direct_message(), on.command("!ticket")],
    history=on.history(max_events=40, include_threads=True),
    reply_mode="thread",  # "thread" | "reply" | "message"
    stream=True,  # progressive edits via m.replace
    allowed_rooms=None,  # or a predicate / list of room ids
    rate_limit="20/minute per room",
)


@helpdesk.tool
async def lookup_ticket(ctx: RunContext[AgentContext[Deps]], ticket_id: str) -> str:
    """Look up an internal ticket by ID."""
    return await ctx.deps.app.tickets.get(ticket_id)


@helpdesk.tool(requires_approval=True)  # human-in-the-loop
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

## 8. Authentication: GitLab SSO

GitLab is an OpenID Connect provider (`https://gitlab.corp.example` is the issuer,
discovery at `/.well-known/openid-configuration`). We register one GitLab
"Application" per department server (scopes: `openid profile email`, optionally
`read_api` for group sync).

**Login flow (standard Matrix SSO, which every Matrix SDK supports):**
1. Frontend calls `GET /_matrix/client/v3/login` → `{"flows":[{"type":"m.login.sso","identity_providers":[{"id":"gitlab","name":"GitLab"}]},{"type":"m.login.token"}]}`.
2. Frontend redirects the browser to
   `/_matrix/client/v3/login/sso/redirect/gitlab?redirectUrl=<frontend callback>`.
3. Server checks `redirectUrl` against an **allowlist** (per frontend team) to prevent
   token leakage via open redirects, then starts OIDC Authorization Code + PKCE
   with GitLab (state and nonce kept in the bus with a TTL).
4. GitLab redirects to our callback (`/_fcs/v1/sso/callback`). We validate the ID
   token (authlib, JWKS cached), then map the user:
   - `localpart` ← GitLab `nickname` (username), normalized to Matrix rules
     (lowercase, allowed characters only). A `user_external_ids(provider, subject)` table
     keyed on GitLab's immutable `sub`, so a username change in GitLab doesn't create a new account.
   - display name ← `name`, email ← `email` (stored as a 3PID for directory search).
   - groups ← `groups_direct` (ID token) or `groups` (userinfo).
5. Server issues a short-lived (2 min), single-use `loginToken` and redirects to
   `redirectUrl?loginToken=...`; the frontend calls `POST /login` with
   `m.login.token` and receives access + refresh tokens.

**Policy hooks driven by GitLab groups (config):**
- `allowed_groups`: the access groups for this department's server (D6). Only
  members may log in; membership is re-checked on every SSO login and token refresh.
- `admin_groups`: server admins (admin API).
- `auto_join`: `{"eng/platform": ["#platform:eng.corp.example"]}` joins users to rooms on login.
- `agent_access`: which groups may invoke which agents.

**Not in v1:** password login, open registration, the Matrix OAuth 2.0 API
(MSC3861, "next-gen auth"). The `AuthProvider` interface keeps those possible later.
Service/bot accounts for other teams' backends use the Application Service API
(section 9) or admin-issued long-lived tokens.

---

## 9. Supporting frontend teams

Since we ship no UI (D2), the API itself is the product.

**Contract**
- **Standard Matrix Client-Server API** is the primary interface. Frontend teams use
  existing SDKs and don't learn a custom protocol:
  `matrix-js-sdk` (web/React), `matrix-nio` / `mautrix-python` (Python),
  `matrix-rust-sdk` (only its non-sliding-sync APIs). We document which endpoints
  are implemented in a generated **compatibility matrix**.
- **`/_fcs/v1` extension API** for things Matrix doesn't cover, all with
  Pydantic models and OpenAPI docs: agent catalogue, server info and capabilities,
  GitLab-group-backed user directory, a simple webhook-to-room endpoint, admin.
  These are versioned, and breaking changes need a new version.
- **Custom event types** are first-class: frontends can send
  `com.corp.<team>.*` message and state events. The server stores and syncs them
  without needing to understand them. We document the naming convention and size limits.
- **OpenAPI:** FastAPI generates docs for everything, Matrix endpoints included
  (with Matrix error schemas), served at `/_fcs/docs` (toggle in config).

**Operational features for frontends**
- CORS: per-origin allowlist (Matrix normally uses `*`; we allow narrowing it).
- SSO `redirectUrl` allowlist per frontend (section 8).
- Rate limits that are documented and returned with `M_LIMIT_EXCEEDED` + `retry_after_ms`.
- Refresh tokens on by default, with configurable access-token lifetime.
- **Application Service API** (`/_matrix/app/v1`, registration YAML): lets other
  teams' *backends* (bridges, notification bots, CI integrations) own a user
  namespace and receive pushed events. This is the standard Matrix way and
  reuses the agent namespace machinery.

**Deliverables for frontend teams**
- `docs/frontend-guide.md`: login with GitLab, sync loop, sending, pagination,
  agents, custom events, error handling.
- `examples/vue-client/` (Vue 3 + Vite + matrix-js-sdk: SSO login, room list, timeline, agent picker) and
  `examples/python-bot/` (matrix-nio), both run in CI against the server.
- A `docker compose` dev stack (server + Postgres + Dragonfly + a mock OIDC
  provider) so frontend teams can develop without real GitLab access.

---

## 10. Configuration (pydantic-settings)

```env
FCS_SERVER_NAME=eng.corp.example
FCS_PUBLIC_BASEURL=https://eng.corp.example/chat
FCS_DATABASE_URL=sqlite+aiosqlite:///./fcs.db        # or postgresql+asyncpg://...
FCS_REDIS_URL=redis://dragonfly:6379/0               # optional
FCS_SIGNING_KEY_PATH=/secrets/signing.key
FCS_FEDERATION__MODE=allowlist                        # allowlist | open | disabled
FCS_FEDERATION__ALLOWLIST=["sales.corp.example","hr.corp.example"]
FCS_ENCRYPTION=disabled                               # disabled | allowed (D4)
FCS_CORS__ALLOW_ORIGINS=["https://chat-ui.corp.example"]
FCS_AUTH__PROVIDER=gitlab
FCS_AUTH__GITLAB__ISSUER=https://gitlab.corp.example
FCS_AUTH__GITLAB__CLIENT_ID=...
FCS_AUTH__GITLAB__CLIENT_SECRET_FILE=/secrets/gitlab_client_secret
FCS_AUTH__GITLAB__ALLOWED_GROUPS=["eng"]
FCS_AUTH__GITLAB__ADMIN_GROUPS=["eng/chat-admins"]
FCS_AUTH__SSO_REDIRECT_ALLOWLIST=["https://chat-ui.corp.example/*"]
FCS_MEDIA__STORE=file                                 # file | s3
FCS_MEDIA__MAX_UPLOAD_MB=50
```

Config can also be built in code (`Settings(...)`), which is the main path when
mounting into a host app.

---

## 11. Key dependencies

| Concern | Choice |
|---|---|
| Web | FastAPI, Starlette, uvicorn |
| Models/validation | Pydantic v2, pydantic-settings |
| DB | SQLAlchemy 2.0 async, Alembic, aiosqlite, asyncpg |
| Cache/bus | redis (`redis.asyncio`), works with Dragonfly |
| Crypto | `signedjson` + `canonicaljson` (matrix.org libs) or `pynacl` directly |
| GitLab SSO (OIDC) | authlib (+ httpx client), joserfc for JWT validation |
| HTTP client (federation) | httpx (HTTP/2), with custom resolver for `.well-known`/SRV |
| DNS SRV | dnspython |
| Agents | pydantic-ai (`pydantic-ai-slim` + chosen provider extras) |
| Media | Pillow (thumbnails), aiofiles; aioboto3 optional |
| Tooling | uv, ruff, mypy/pyright, pytest + pytest-asyncio, hypothesis, testcontainers |

Extras: `fast-chat-server[postgres]`, `[redis]`, `[agents]`, `[s3]`, `[all]`.
(authlib is a core dependency because GitLab SSO is the only login method.)

---

## 12. Risks and open questions

**Open**
1. **State resolution and federation correctness.** This is where homeservers go
   wrong. Mitigate by isolating it in `core`, using spec vectors, Complement, and
   (optionally) differential testing against Synapse in CI.
2. **Access-group design (D6).** Which GitLab group(s) grant access to each
   department server, and whether subgroups inherit access. This is configuration,
   not code, but it should be agreed before rollout.
3. **Data retention/compliance** (legal hold, export). Confirm requirements before Phase 4.

**Resolved:** root paths (D1), Element X / Sliding Sync (D2), identity provider (D3),
encryption (D4), package name (D5), single GitLab (D6), group claims (D7),
frontend stack (D8).

---

## 13. Suggested first milestones (concrete)

1. Repo scaffolding (uv, ruff, pytest, CI matrix SQLite × Postgres × {no redis, redis}).
2. `core/canonical_json`, `signing`, `hashing`, `redaction` with spec vectors.
3. Storage models + first Alembic migration; `MatrixServer.install()` with
   `/versions`, `/.well-known`, `/key/v2/server`.
4. GitLab SSO login (tested against a mock OIDC provider) + whoami + createRoom/send/sync;
   a `matrix-js-sdk` script logs in and chats in CI.
5. `agents` MVP: an echo-style agent with `TestModel`, mention trigger, threaded reply.
