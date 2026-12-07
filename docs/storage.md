# `storage`: database access, schema and migrations

`src/fast_chat_server/storage/` is the persistence layer. It wraps an async
SQLAlchemy 2.0 engine for SQLite (`aiosqlite`) or Postgres (`asyncpg`), defines
the ORM schema, allocates stream positions for `/sync`, and runs Alembic
migrations. It does not contain business logic: the `services` and `federation`
packages run their own queries through the sessions `Database` hands out. Room
state at events (state groups) is stored here but loaded and written by
`services/state.py`, which is documented below as well.

## File map

| File | Contents |
|---|---|
| `storage/__init__.py` | Re-exports `Database`. |
| `storage/database.py` | `Database`: engine, SQLite pragmas, `read()` / `write()` sessions, write lock. |
| `storage/models.py` | Declarative ORM models (`Base`) for every table. |
| `storage/streams.py` | `allocate_stream_positions`, `current_stream_position`. |
| `storage/migrate.py` | `upgrade_database`, `downgrade_database`, `alembic_config`. |
| `storage/migrations/env.py` | Alembic environment (runtime connection or `FCS_DATABASE_URL`). |
| `storage/migrations/versions/` | `0001_initial_schema` to `0011_user_connections`. |
| `alembic.ini` (repo root) | Development only: used by the `alembic` command line. |
| `services/state.py` | `StateStore`: state groups (delta encoding, cache) and state resolution against the database. |

## Configuration

| Setting | Default | Effect |
|---|---|---|
| `database_url` (`FCS_DATABASE_URL`) | `sqlite+aiosqlite:///./fcs.db` | `sqlite+aiosqlite://...` or `postgresql+asyncpg://...`. Any other backend raises `ValueError`. |
| `database_echo` (`FCS_DATABASE_ECHO`) | `false` | Passed to SQLAlchemy as `echo` (logs SQL). |
| `auto_migrate` (`FCS_AUTO_MIGRATE`) | `true` | Run `upgrade_database` in `MatrixServer.startup()`. |

## `Database` (`storage/database.py`)

`Database(url, *, echo=False)` creates the engine and a session factory
(`expire_on_commit=False`, so ORM objects stay readable after commit). Useful
attributes: `dialect` (`"sqlite"` or `"postgresql"`), `is_sqlite`, `is_postgres`,
`in_memory`, and `engine`.

Two context managers hand out `AsyncSession`s:

- `read()`: a session for queries. Do not write through it; nothing commits it.
- `write()`: a session inside `session.begin()`. It commits when the block exits
  normally and rolls back on an exception.

```python
async with db.write() as session:
    session.add(User(user_id="@a:example.org", created_ts=1))

async with db.read() as session:
    ids = (await session.execute(select(User.user_id))).scalars().all()
```

Application code normally uses `MatrixServer.transaction()` (`app.py`) instead
of `db.write()`. It wraps `db.write()` and, after the commit, wakes `/sync`
waiters and hands newly persisted events to the federation sender and event
listeners.

### SQLite behaviour

- Every new connection runs `PRAGMA foreign_keys=ON`, `busy_timeout=5000`,
  `journal_mode=WAL` and `synchronous=NORMAL` (`_sqlite_on_connect`).
- Writes are serialised by an `asyncio.Lock` held for the whole `write()` block.
  SQLite allows one writer at a time, so writers queue on the lock instead of
  failing with `database is locked`. Reads do not take the lock (WAL lets them
  run alongside a writer).
- The lock is per `Database` object, so it only protects one process. A SQLite
  deployment must run a single process. Nothing checks this: `fcs run` always
  runs one process, and when the server is mounted into a host app (or several
  `fcs run` processes share a file), keeping it to one process is the
  operator's job.
- In-memory SQLite (`sqlite+aiosqlite://` or `:memory:`) uses a `StaticPool` with
  one shared connection (otherwise every session would see a different empty
  database). Sessions then share a transaction, so `read()` also takes the write
  lock, unless the lock is already held (to avoid deadlocking a read nested in a
  write). Use it for experiments only. Tests use temporary files instead
  (`docs/PLAN.md`, judgement call J11).

### Postgres behaviour

- No write lock; the pool uses `pool_pre_ping=True`. Several workers can share
  one database.
- Event creation for a room is serialised with `SELECT ... FOR UPDATE` on the
  `rooms` row: `EventService.get_room(session, room_id, lock=True)` in
  `services/events.py`, used for local events and incoming federation events.
  On SQLite the lock flag does nothing because the write lock already
  serialises writers. Incoming federation also takes an in-process per-room
  `asyncio.Lock` (`federation/inbound.py`).
- Stream allocation holds a row lock until commit (see Streams).
- Migrations take a transaction-level advisory lock (see Migrations).

## Schema (`storage/models.py`)

Conventions: times are milliseconds since the epoch in `BigInteger` columns;
JSON is stored as `Text` on both backends (no JSONB); IDs are `String(255)`;
auto-increment keys use `BigIntPK` (`BIGINT`, but `INTEGER` on SQLite so it
aliases the rowid). `NAMING_CONVENTION` gives constraints stable names, which
keeps autogenerated migrations and SQLite batch mode predictable.

### Users and authentication

| Table | Model | Notes |
|---|---|---|
| `users` | `User` | `user_type` is null for people, `"agent"` for agents; `is_admin`, `is_deactivated`. |
| `user_external_ids` | `UserExternalId` | `(provider, subject)` → user, e.g. GitLab's immutable `sub`. |
| `user_passwords` | `UserPassword` | Password hash per user (`auth.password_login`). Users without a row cannot sign in with a password. |
| `devices` | `Device` | Primary key `(user_id, device_id)`; last seen time and IP. |
| `access_tokens` | `AccessToken` | Only `token_hash` (SHA-256) is stored. Cascades with the device and with its refresh token. |
| `refresh_tokens` | `RefreshToken` | `next_token_id` is set once the token is exchanged; reuse after that revokes the chain. |
| `filters` | `Filter` | Client `/filter` bodies. |
| `account_data` | `AccountData` | Global (`room_id = ''`) and per-room; `stream_id` comes from the `main` stream. |

### Rooms, events and the DAG

| Table | Model | Notes |
|---|---|---|
| `rooms` | `Room` | `room_version`, `creator`, `is_public`, `current_state_group`. |
| `events` | `Event` | One row per event we know, accepted or not (columns below). |
| `event_edges` | `EventEdge` | `prev_events` edges (`event_id` → `prev_event_id`). |
| `event_auth` | `EventAuth` | `auth_events` edges. |
| `room_forward_extremities` | `RoomForwardExtremity` | Current DAG tips; used as `prev_events` for new local events. |
| `room_memberships` | `RoomMembership` | Every non-rejected membership event (history and sync). |
| `event_txn_ids` | `EventTxnId` | Client transaction IDs for idempotent sends. |
| `room_aliases` | `RoomAlias` | Local aliases. |
| `receipts` | `Receipt` | One per `(room, type, user, thread)`; `thread_id = ''` for unthreaded; `stream_id` from `main`. |

Important `events` columns:

- `json`: the PDU as canonical JSON text, without `event_id`, so it can be served
  again byte for byte. It is not rewritten when the event is redacted.
- `stream_ordering`: unique position in the server's local order. New events
  (local and federated, outliers included) get the next position of the `main`
  stream. Backfilled events get negative positions (see Streams). `/sync`,
  `/messages` and outbound federation all order and filter by this column.
- `depth`: the DAG depth from the PDU. New local events use the room's maximum
  depth plus one.
- `outlier`: the event is known (auth chains, state received when joining) but
  not placed in the room DAG; it has no `state_group`.
- `rejected_reason`: set when the event failed the authorization rules. Rejected
  events are kept, never change state, and are never used as auth events.
- `soft_failed`: the event passed auth against its own state but not against the
  room's current state. It is stored but hidden from clients and is never a
  forward extremity.
- `state_group`: the room state *before* this event. The state after it is that
  group plus the event itself, if it is an accepted state event
  (`StateStore.after`). Null for outliers and backfilled events.
- `replaces_state`: for state events, the event this one replaced (gives clients
  `prev_content`).
- `redacted_by`: the redaction that applies to this event; the redacted form is
  computed when serving (`services/serialize.py`).

`services/events.py` `visible_event()` is the standard filter for what clients
may see: `outlier = false`, `rejected_reason IS NULL`, `soft_failed = false`.

### State

| Table | Model | Notes |
|---|---|---|
| `current_state_events` | `CurrentStateEvent` | `(room_id, type, state_key) → event_id`, with `membership` denormalised for "which rooms is this user in" queries. |
| `state_groups` | `StateGroup` | Immutable state maps stored as deltas. |

A state group row has `prev_group`, `chain_length` and `delta`, a JSON list of
`[type, state_key, event_id]` sorted by type and state key, where an `event_id`
of `null` removes the key. With `prev_group` null the delta is a full snapshot.

`StateStore` (`services/state.py`) owns this table:

- `store(session, room_id, state, prev_group=...)` writes a delta against
  `prev_group`, or returns `prev_group` itself if the state is unchanged. When
  the chain would reach `SNAPSHOT_INTERVAL` (50) it writes a full snapshot
  instead, so loading never walks more than 50 rows.
- `load(session, group_id)` walks `prev_group` back to a snapshot (or a cached
  group) and applies the deltas forward. Results are kept in a per-process LRU
  cache of `CACHE_SIZE` (1024) groups. Groups created in the current session are
  not cached, because the transaction may still roll back.
- `current_group(session, room)` returns `rooms.current_state_group`, creating
  it from `current_state_events` for rooms that predate state groups.
- `before(...)` / `after(...)` give the state around an event.
- `event_map(...)` loads events plus their full auth chains (through
  `event_auth`) and the IDs of rejected ones; `resolve(...)` feeds them to
  `core.state_res.resolve_state`.

`current_state_events` and `rooms.current_state_group` describe the same state.
`EventService.set_current_state` (`services/events.py`) updates both, after
state resolution over the forward extremities for federated events; local state
events update them directly.

### Federation

| Table | Model | Notes |
|---|---|---|
| `federation_destinations` | `FederationDestination` | Per remote server: `last_stream` (highest `main` position delivered or skipped), `failures`, `retry_after_ts`. There is no outbox table; pending events are read from `events` by `stream_ordering`. |
| `federation_inbound_txns` | `FederationInboundTxn` | `(origin, txn_id)` → stored response, so a retried `/send` gets the same answer. Rows older than 24 hours are deleted (checked at most hourly, `api/federation/server.py`). |
| `remote_server_keys` | `RemoteServerKey` | Fetched verify keys with `valid_until_ts`; `expired_ts` for old verify keys. |

### Media, agents and administration

| Table | Model | Notes |
|---|---|---|
| `media` | `Media` | Metadata only (`content_type`, `size`, `sha256`, uploader, `quarantined`). Files live in the media store (`media_store/`, local disk or S3; see `docs/media.md`). |
| `remote_media` | `RemoteMedia` | Cached copies of other servers' media, keyed by `(origin, media_id)`; `last_access_ts` drives expiry (`media.remote_cache_days`). |
| `forgotten_rooms` | `ForgottenRoom` | Rooms a user forgot (`/forget`), keyed by user and room, with the membership event they forgot at. A later membership event makes the row stale. |
| `agent_runs` | `AgentRun` | One row per agent invocation: status, model, token and request counts, active time, `paid_by` (`"server"` or `"user"`), error. |
| `agent_pending_approvals` | `AgentPendingApproval` | Runs paused on tools that need approval, with the pydantic-ai message history; survives restarts. |
| `user_llm_providers` | `UserLlmProvider` | The LLM provider a person set up (`agents.credentials = "user"`); the API key is encrypted with `agents.credentials_key`. |
| `user_connections` | `UserConnection` | A person's token for a company service (`agents.connections`), encrypted with `agents.credentials_key`; `status` is `"refused"` once the service rejects it. |
| `blocked_rooms` | `BlockedRoom` | Rooms shut down by an admin. |
| `admin_audit` | `AdminAuditEntry` | Every admin API change; `detail` is JSON. |

### Streams table

`stream_positions` (`StreamPosition`) holds one counter per stream name.

## Streams (`storage/streams.py`)

`allocate_stream_positions(session, stream, count=1)` reserves `count`
positions and returns the highest one. It must run inside a write transaction.
It inserts the stream row if missing (`INSERT ... ON CONFLICT DO NOTHING`, using
the dialect's `insert`) and then runs `UPDATE ... SET position = position + count
RETURNING position`. This needs SQLite 3.35 or later.

On Postgres the `UPDATE` holds the row lock until the transaction commits, so
positions become visible in allocation order. That serialises all writers of one
stream, which is acceptable at department scale and means `/sync` never has to
handle gaps from transactions committing out of order.
`current_stream_position(session, stream)` returns the current value, or 0.

Streams in use:

| Name | Constant | Used for |
|---|---|---|
| `main` | `MAIN_STREAM` in `services/events.py` | `events.stream_ordering` for every new event, plus `account_data.stream_id` and `receipts.stream_id` (`services/ephemeral.py`). The `s<main>_<typing>` sync token (`services/sync.py`) carries it; typing has its own in-memory counter. |
| `backfill` | `BACKFILL_STREAM` in `federation/backfill.py` | History fetched with `/backfill`. |

Backfilled events count down: a batch of `n` events allocates `n` positions on
`backfill` (giving `top`), and the oldest event gets `-top`, the newest
`-(top - n + 1)`. Each later batch is therefore lower than the previous one, and
all backfilled events sort before everything stored normally. `/messages` orders
by `stream_ordering`, so they read as older history; incremental `/sync` never
returns them because sync tokens are never negative. An outlier that turns up in
a backfill batch is moved into the timeline by setting `outlier = false` and
giving it a negative position.

## Migrations

Migrations are Alembic scripts in `storage/migrations/versions/`, numbered
`0001` to `0011` (`file_template = %%(rev)s_%%(slug)s` in `alembic.ini`).

| File | Changes |
|---|---|
| `0001_initial_schema.py` | `users`, `user_external_ids`, `devices`, `access_tokens`, `refresh_tokens`, `rooms`, `events`, `event_edges`, `event_auth`, `room_forward_extremities`, `current_state_events`, `room_memberships`, `stream_positions`, `remote_server_keys`. |
| `0002_phase_1_tables.py` | `account_data`, `filters`, `media`, `receipts`, `room_aliases`, `event_txn_ids`; adds `events.replaces_state`. |
| `0003_agent_runs.py` | `agent_runs`, `agent_pending_approvals`. |
| `0004_federation_and_state_groups.py` | `federation_destinations`, `federation_inbound_txns`, `state_groups`; adds `events.state_group`, `events.soft_failed` and `rooms.current_state_group`. |
| `0005_admin_api.py` | `admin_audit`, `blocked_rooms`. |
| `0006_agent_run_active_time.py` | Adds `agent_runs.active_ms` (default `0`). |
| `0007_forgotten_rooms.py` | `forgotten_rooms`. |
| `0008_user_passwords.py` | `user_passwords`. |
| `0009_remote_media.py` | `remote_media`. |
| `0010_user_llm_providers.py` | `user_llm_providers`; adds `agent_runs.paid_by` (default `"server"`). |
| `0011_user_connections.py` | `user_connections`. |

At runtime the server does not use `alembic.ini`. `storage/migrate.py` builds a
`Config` pointing at the migrations directory, passes an open connection through
`config.attributes["connection"]`, and runs `command.upgrade` (or `downgrade`)
inside one transaction. On Postgres it first takes
`pg_advisory_xact_lock(0x46435331)`, so workers starting at the same time do not
migrate concurrently. Migrations run:

- at startup in `MatrixServer.startup()` when `auto_migrate` is true (default);
- with `fcs migrate` (`cli.py`), which reads settings from the environment.

`downgrade_database(db, revision)` exists for tests; there is no CLI command for
it.

`storage/migrations/env.py` configures Alembic with `target_metadata =
Base.metadata`, `compare_type=True`, and `render_as_batch=True` on SQLite (SQLite
cannot alter most columns in place, so changes are done by copying the table).
Offline (`--sql`) mode is not supported. Without a runtime connection it creates
its own engine from `FCS_DATABASE_URL` (default `sqlite+aiosqlite:///./fcs-dev.db`).

### Adding a migration

1. Change `storage/models.py`.
2. Bring a development database to the current head, then autogenerate:

   ```bash
   FCS_DATABASE_URL=sqlite+aiosqlite:///./dev.db uv run alembic upgrade head
   FCS_DATABASE_URL=sqlite+aiosqlite:///./dev.db uv run alembic revision --autogenerate -m "..."
   ```

   Existing revision IDs are sequential (`"0001"` ... `"0011"`). Alembic generates
   a random hex ID unless you pass one, so add `--rev-id 0012` (the next number)
   to keep the convention.
3. Read the generated file. Check that it works on both SQLite (batch mode) and
   Postgres, that `downgrade()` reverses `upgrade()`, and that new non-null
   columns on existing tables have a server default or a data migration.
4. Run the storage tests on both backends (below). `test_migrations_match_models`
   fails if models and migrations disagree, and
   `test_migrate_is_idempotent_and_reversible` upgrades, downgrades to `base` and
   upgrades again.

Never edit a migration that has been released; add a new one.

## Known limitations

- SQLite is single-process only, and nothing checks it.
- Writers of one stream are serialised on Postgres by the stream row lock.
- There is no pruning of state groups or old events.
- The state group cache is per process and never invalidated (groups are
  immutable, so it does not need to be).
- Event JSON is stored as text on Postgres too; there are no JSON queries.
- `docs/PLAN.md` describes pieces that do not exist: `storage/dialects.py`,
  repository classes, `state_group_edges` / `state_groups_state`, a
  `federation_outbox` table, a composite multi-stream sync token, Postgres
  sequences for stream positions, JSONB, and end-to-end encryption tables.

## Tests

- `tests/unit/storage/test_storage.py`: migrations match the models (Alembic
  `compare_metadata`), migrate is idempotent and reversible, `write()` commits
  and rolls back, stream allocation is sequential and correct under 25
  concurrent writers, a SQLite file uses WAL with foreign keys on, unknown
  backends are rejected.
- `tests/integration/`: most integration tests run a full `TestHomeserver` on
  the parametrised database. The federation fixture puts one server on SQLite and
  the other on Postgres when one is configured.
- `tests/integration/test_federation_backfill.py` covers backfilled history end
  to end (a joining server paginating back, an unreachable origin, tampered
  events not being shown).

The `db` and `database_url` fixtures in `tests/conftest.py` run each test on a
temporary SQLite file, and also on Postgres when `FCS_TEST_DATABASE_URL` is set:

```bash
export FCS_TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/fcs_test
uv run pytest tests/unit/storage
```

Before each Postgres test the fixture runs `DROP SCHEMA public CASCADE` and
`CREATE SCHEMA public`, so point it at a dedicated database. CI
(`.github/workflows/`) runs the suite with SQLite and with a `postgres:16`
service.
