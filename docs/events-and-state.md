# Events, state and the notifier

This document covers how events are created, stored, turned into client JSON
and delivered to `/sync`. It is written for backend developers working on
`src/fast_chat_server`. The code is the source of truth; file references are
relative to that package.

| Module | Main class / function | Role |
|---|---|---|
| `services/events.py` | `EventService` | Build, authorise, sign and persist events; current state; redactions |
| `services/state.py` | `StateStore` | State groups (room state at an event), state resolution against the DB |
| `services/serialize.py` | `EventSerializer` | Stored rows to the Matrix "client event" format |
| `services/notifier.py` | `StreamNotifier`, `request_wake` | Wake long-polling `/sync` requests, across processes |
| `storage/streams.py` | `allocate_stream_positions` | Monotonic stream positions (the ordering `/sync` relies on) |
| `app.py` | `MatrixServer.transaction()` | Write transaction plus post-commit dispatch |

## Storage model in brief

Events live in the `events` table (`storage/models.py`, class `Event`). The
columns that matter for this document:

- `json`: the full signed PDU as canonical JSON, without `event_id`.
  `load_event_json()` parses it and adds `event_id` back.
- `stream_ordering`: the event's position in a stream. Unique. Local and
  federated events get positive positions from the `main` stream; backfilled
  history gets negative positions (see below).
- `state_group`: the state group holding the room state *before* this event.
  `None` for outliers.
- `replaces_state`: for state events, the event ID it replaced in the state it
  was built on. The serializer uses it for `prev_content`.
- `redacted_by`: set when a valid redaction targets the event.
- `outlier`, `rejected_reason`, `soft_failed`: flags for federated events.

Other tables used here: `current_state_events` (one row per `(room, type,
state_key)`, with a denormalised `membership` column), `room_forward_extremities`,
`event_edges` (prev events), `event_auth` (auth events), `room_memberships`
(membership history), `event_txn_ids` (client transaction IDs), `state_groups`
and `stream_positions`.

`visible_event()` in `services/events.py` is the SQL filter for events clients
may see: `outlier = false AND rejected_reason IS NULL AND soft_failed = false`.
`/sync`, `/messages` and `/context` timelines all use it.

## Stream positions (`storage/streams.py`)

`allocate_stream_positions(session, stream, count=1)` upserts the row for
`stream` in `stream_positions`, then runs `UPDATE ... SET position = position +
count RETURNING position` and returns the highest reserved position. It must run
inside a write transaction.

On Postgres the `UPDATE` takes a row lock that is held until commit, so writers
of one stream are serialised and positions become visible in order. There are no
gaps for `/sync` to worry about. SQLite already has a single writer
(`Database.write()` takes an in-process `asyncio.Lock`).

`current_stream_position(session, stream)` reads the counter (0 if missing).

Streams in use:

| Stream name | Used by | Notes |
|---|---|---|
| `main` (`MAIN_STREAM`) | local events (`_persist`), federated events (`persist_federated`, including outliers), account data and receipts (`UserDataService`) | The `s<main>_...` part of sync tokens |
| `backfill` | `federation/backfill.py` | Stored as negative `stream_ordering` (`-(top - i)`), so backfilled events sort before everything else and never appear in incremental `/sync` |

Typing is not a stream: it is an in-memory serial on `TypingTracker`
(`services/ephemeral.py`). `federation/outbound.py` reads the `main` position
to record what each destination has received (see `federation.md`).

## EventService (`services/events.py`)

`MatrixServer.events` is the single instance. All write methods expect to run
inside `MatrixServer.transaction()`.

### Reads

- `get_room(session, room_id, lock=False)`: loads the `Room` row, 404
  `M_NOT_FOUND` if missing. With `lock=True` on Postgres it uses
  `SELECT ... FOR UPDATE`, which serialises event creation per room.
- `current_state(session, room_id)`: returns a `StateMap`
  (`{(type, state_key): event_dict}`) by joining `current_state_events` with
  `events`.
- `membership(session, room_id, user_id)`: the user's current membership string
  from `current_state_events`, or `None`.
- `get_events(session, ids)`: `{event_id: Event row}`.
- `lookup_txn(session, TxnKey)`: the event ID already sent with this
  `(user_id, device_id, txn_id)`, for idempotent `PUT .../send/...`.

### `prepare_event`

Builds an unsigned event on top of the room's current state and authorises it.
Used for local events and for the join/leave templates handed to other servers.

1. `get_room(..., lock=True)` and `get_room_version(room.room_version)`.
2. `current_state()`.
3. `prev_events`: the room's forward extremities, sorted, at most
   `MAX_PREV_EVENTS` (10).
4. `depth`: `max(events.depth for the room) + 1`.
5. `origin_server_ts = now_ms()`, optional `state_key`, then `extra` merged in
   (used for the top-level `redacts` key before room version 11, and for
   membership template fields).
6. `auth_events`: event IDs of the state entries named by
   `auth_types_for_event()`.
7. `check_auth_rules(event, state, version)`; an `AuthError` becomes
   `MatrixError(403, M_FORBIDDEN)`.

Returns `(event, room, version, state)`.

### `create_event`

`prepare_event()`, then `_check_policy()` (rejects `m.room.encryption` with 403
when `settings.encryption == "disabled"`), then `_persist()`. Returns the
persisted event dict including `event_id`.

The optional `cosign` callback receives the signed event and the state before
it, and returns it with extra signatures. `RoomService._send_membership` uses it
for invites to users on other servers
(`federation.membership.invite_remote`). If the returned event hashes to a
different event ID, `_persist` raises 502.

`create_room_event()` is the special case for `m.room.create`: no prior state,
auth failure is a 400 `M_BAD_JSON`.

### `_persist` (local events)

1. `hash_and_sign_event()` with the server's signing key, then
   `compute_event_id()` (reference hash). `compute_event_id()` raises for room
   versions 1 and 2, which use server-assigned IDs; rooms created here are
   version 10 or 11 (`CREATABLE_ROOM_VERSIONS`).
2. Optional `cosign`.
3. Canonical JSON (strict from room version 6); more than `MAX_EVENT_BYTES`
   (65536) is 413 `M_TOO_LARGE`.
4. `allocate_stream_positions(session, "main")`.
5. For state events, `replaces` is the event ID currently in state for that key.
6. `before_group = state.current_group(session, room)`; the new `Event` row
   gets `state_group=before_group`.
7. For state events: load the group, set the new key, and store the result as
   the room's new `current_state_group` (a delta against `before_group`).
8. Insert `event_edges` and `event_auth` rows.
9. Forward extremities: delete the ones the event references (its
   `prev_events`), insert this event. Local events reference up to 10
   extremities, so with more than 10 the rest stay and the next event merges
   them.
10. For state events: replace the `current_state_events` row; for
    `m.room.member` also insert a `room_memberships` row.
11. `m.room.redaction`: `_apply_redaction()`.
12. Insert the `event_txn_ids` row if a `TxnKey` was given.
13. `request_wake(session)`, append the event to
    `session.info[NEW_EVENTS_KEY]`, bump the `events` metric (`source="local"`).

### `persist_federated`

Stores an already-signed event from another server. Called from
`federation/inbound.py` and `federation/membership.py`.

- Does nothing if the event ID already exists.
- `state_before=None` stores an **outlier**: known (auth chains, state received
  when joining) but not in the DAG. It still gets a `main` stream position.
- Otherwise the state before the event is stored as a state group, as a delta
  against the state group of the first `prev_event` that has one.
- `rejected_reason` and `soft_failed` are stored as given. Membership rows are
  written for any non-rejected `m.room.member`.
- If the event is an outlier, rejected or soft-failed, it stops there: no
  extremity change, no wake-up, no dispatch.
- For accepted events: remove its `prev_events` from the forward extremities and
  add the event; compute `state.after()` for each remaining extremity;
  `state.resolve()` them (state resolution v2, `core/state_res.py`); write the
  result with `set_current_state()`.
- Redactions are applied against the new current state.
- `request_wake()` and append to `NEW_EVENTS_KEY`, like local events.

`set_current_state(session, room, state)` stores a new state group for the room
and rewrites only the changed and removed rows of `current_state_events`.

### Redactions

`_apply_redaction()` finds the target (`content.redacts` for room versions with
`redacts_in_content`, i.e. version 11; top-level `redacts` before that). It sets
`target.redacted_by` if the target exists, is in the same room, is not already
redacted, and `redaction_allowed()` holds: the redaction's sender is on the same
server as the target's sender (the spec trusts a server with its own users'
events), or has at least the room's `redact` power level. The stored JSON is
never rewritten: redaction is applied when serialising (`core/redaction.py`,
`redact_event()`).

Backfilled redactions go through the same `_apply_redaction()`, with the
redaction's own auth events as the state (`federation/backfill.py`,
`_apply_redactions`).

The client endpoint (`PUT /rooms/{roomId}/redact/{eventId}/{txnId}`) is
stricter: `client_may_redact()` lets a user redact their own events, or others'
with the `redact` level, and answers 403 otherwise (another user on the same
server is not enough). It always puts `redacts` in content and, before room
version 11, also at the top level via `extra`.

## StateStore (`services/state.py`)

`MatrixServer.state` keeps room state as **state groups**: immutable maps of
`(type, state_key) -> event_id` stored in `state_groups`.

### Delta encoding and snapshots

`store(session, room_id, state, prev_group=None)`:

- If `prev_group` is given and the state equals it, returns `prev_group` (no new
  row).
- If `prev_group`'s `chain_length + 1 < SNAPSHOT_INTERVAL` (50), writes a delta:
  `[type, state_key, event_id]` for changed keys, `[type, state_key, null]` for
  removed keys, with `chain_length = prev.chain_length + 1`.
- Otherwise (or without `prev_group`) writes a full snapshot with
  `prev_group = NULL` and `chain_length = 0`.
- The new group ID is recorded in `session.info["fcs_new_state_groups"]`.

`load(session, group_id)` walks `prev_group` links back to a snapshot (or to a
group already in the cache), then applies the deltas forward.

### Cache

A process-local LRU (`OrderedDict`, `CACHE_SIZE = 1024` groups). `load()` returns
copies. Groups created in the current session are **not** cached by that
session, because the transaction may still roll back and the ID be reused. They
are cached the first time a later session loads them. Groups are immutable, so
the cache never needs invalidation.

### Queries

- `current_group(session, room)`: `room.current_state_group`, created from
  `current_state_events` on first use (rooms created before state groups
  existed).
- `before(session, event_id)`: state before the event, or `None` (outliers).
- `after(session, event_id)`: state before plus the event itself if it is a
  state event that was not rejected (soft-failed ones count); `None` if the
  event is unknown or an outlier.
- `event_map(session, ids)`: the events plus their full auth chains, and the set
  of rejected ones; input to state resolution.
- `resolve(session, version, state_sets)`: deduplicates the sets; one unique set
  is returned as-is, otherwise `core.state_res.resolve_state()` runs.

`state_after(event, before)` is a pure helper: `before` plus the event if it
has a `state_key` (no rejection check). `federation/inbound.py` uses it for
state fetched from another server.

## EventSerializer (`services/serialize.py`)

Turns `Event` rows into client events. Create one per request: it caches room
versions in the instance.

`serialize(session, rows, *, user_id=None, device_id=None, include_room_id=True)`:

- Keeps only `content`, `event_id`, `origin_server_ts`, `sender`, `type`,
  `state_key`, `room_id` (`CLIENT_KEYS`). `room_id` is dropped when
  `include_room_id=False` (the `/sync` room sections).
- For `m.room.redaction`, adds top-level `redacts` from wherever the room
  version stores it.
- `unsigned.age`: `now - origin_server_ts`, never negative.
- Redacted events (`redacted_by` set and the redaction row found): the PDU is
  passed through `redact_event()` and `unsigned.redacted_because` holds the
  redaction event in client format.
- State events with `replaces_state`: `unsigned.replaces_state`, plus
  `prev_content` and `prev_sender` if the replaced event exists and is not
  itself redacted.
- `unsigned.transaction_id`: only when `user_id` and `device_id` are passed and
  the event was sent by that device with a transaction ID.

`strip_state(event)` gives the stripped form (`type`, `state_key`, `sender`,
`content`) used in `invite_state`.

## StreamNotifier (`services/notifier.py`)

Long-polling `/sync` requests sleep until "something changed". Wake-ups are only
hints; a woken request re-reads the database.

- `request_wake(session)` sets a flag in `session.info`. Writers call it when
  they change anything `/sync` reports (events, account data, receipts,
  memberships stored by `federation/membership.py`).
- After commit, `MatrixServer.transaction()` checks `wake_requested(session)`
  and calls `notifier.wake()`, which publishes `"1"` on the bus channel `wake`.
- Every process runs `StreamNotifier._listen()`, subscribed to `wake`. Each
  message increments a local `generation` counter and `notify_all()`s an
  `asyncio.Condition`.
- `wait(generation, timeout)` returns `True` once the counter differs from the
  value the caller saw, `False` on timeout.
- `close()` (server shutdown) wakes every waiter, and from then on `wait()`
  returns `False` at once, so long-polls finish instead of being cancelled.

The bus decides the reach: the in-memory bus (`bus/memory.py`) only reaches the
current process; with `redis_url` set, `bus/redis.py` uses Redis/Dragonfly
pub/sub, so a write on one worker wakes `/sync` requests on all workers. If the
subscription fails, the listener bumps the generation (waking everyone) and
resubscribes after a second.

Waiters compare generations, never stream positions, so transactions that
commit out of order cannot cause a lost wake-up. `SyncService._sync` reads
`notifier.generation` *before* computing the response, so a wake-up that arrives
during the computation makes the following `wait()` return immediately.

Typing changes call `notifier.wake()` directly (`TypingTracker._changed`), since
they involve no transaction.

## Post-commit dispatch: `MatrixServer.transaction()` (`app.py`)

```python
async with self.db.write() as session:
    yield session
if wake_requested(session):
    await self.notifier.wake()
for event in session.info.get(NEW_EVENTS_KEY, ()):
    if self.federation.enabled:
        self.federation.outbound.on_event(event)
    for listener in self._event_listeners:
        listener(event)  # exceptions are logged and swallowed
```

The code after `yield` only runs if the transaction committed. `NEW_EVENTS_KEY`
(`"fcs_new_events"`) holds every event persisted in the transaction, local and
federated, in order.

- `federation.outbound.on_event` ignores events whose sender is not local; for
  local events it finds the other servers in the room (plus the target's server
  for membership events) and queues the event for them.
- `add_event_listener()` registers listeners; the agent runtime
  (`agents/runtime.py`) is the in-tree user. Listeners must not block.

Only events persisted in the same process are dispatched. Other workers learn
about them from the database when woken.

## Life of a message: Alice sends, Bob syncs

Both users are local and joined to the room. Bob has a `/sync` long-poll open.

1. **Request.** The client sends
   `PUT {prefix}/_matrix/client/v3/rooms/{roomId}/send/m.room.message/{txnId}`.
   The client sub-app routes it to `send_event()` in `api/client/rooms.py`.
   Dependencies: `require_auth` (`api/deps.py`) reads the bearer token (or the
   deprecated `access_token` query parameter) and calls
   `AuthService.authenticate()`, which yields a `Requester`; `json_body` parses
   the body into a dict.
2. **Transaction.** `send_event()` opens `server.transaction()`, which opens
   `Database.write()` (a SQLAlchemy transaction; on SQLite also the writer
   lock).
3. **Idempotency.** `EventService.lookup_txn()` with
   `TxnKey(user_id, device_id, txn_id)`. If found, the stored event ID is
   returned and nothing else happens.
4. **Build and authorise.** `EventService.create_event()` calls
   `prepare_event()`: lock the room row (Postgres), load current state, take
   forward extremities as `prev_events`, set `depth`, pick `auth_events`, run
   `check_auth_rules()`. Then `_check_policy()`.
5. **Persist.** `_persist()` signs and hashes, computes the event ID, checks
   size, allocates the next `main` stream position, inserts the `events` row
   (with `state_group` = current group), edges, auth rows, replaces the forward
   extremities it references with itself, records the transaction ID, calls
   `request_wake()` and appends to `NEW_EVENTS_KEY`.
6. **Commit.** Leaving the `async with` commits. `transaction()` then calls
   `notifier.wake()` (bus publish on `wake`), passes the event to
   `federation.outbound.on_event()` if federation is enabled, and to every event
   listener (agents).
7. **Response.** `send_event()` returns `{"event_id": ...}`.
8. **Wake-up.** On every process, `StreamNotifier._listen()` receives the bus
   message and bumps `generation`. Bob's request is inside
   `SyncService._sync()`, blocked in `notifier.wait(generation, remaining)`; it
   returns `True`.
9. **Recompute.** `_sync()` loops and calls `_compute()`: reads
   `current_stream_position("main")` as `to_pos`, finds Bob's memberships, and
   for the room calls `_joined_room()` with `since_pos` from Bob's token.
   `_timeline()` selects visible events with `since_pos < stream_ordering <=
   to_pos`, newest first, `limit + 1` rows to compute `limited`.
10. **Serialise.** `EventSerializer.serialize()` produces the client event
    (`include_room_id=False`). Bob's device did not send it, so there is no
    `transaction_id`; Alice's own `/sync` would include it.
11. **Respond.** `has_changes` is true, so `_sync()` returns the response with
    `next_batch = s{to_pos}_{typing_serial}`. Bob's client stores it and
    long-polls again.

If Bob's request is served by another worker, steps 8 to 11 happen there; it
only needs the Redis bus to receive the wake-up and the shared Postgres
database to read the event.

## Tests

- `tests/integration/test_rooms.py`: signing and hashing, transaction ID
  idempotency, long-poll wake-up, timeout and release on shutdown, redaction, pagination, profile
  changes as member events.
- `tests/unit/core/`: auth rules, redaction algorithm, signing spec vectors,
  state resolution, non-strict canonical JSON in room versions 1–5.
- `tests/unit/storage/test_storage.py`, `tests/unit/test_bus.py`: storage and bus
  backends.
- `tests/integration/test_federation*.py`: `persist_federated`, state resolution
  and backfill over federation; `test_federation_fixes.py` also covers
  extremities beyond `MAX_PREV_EVENTS` and redactions by the sender's server.
