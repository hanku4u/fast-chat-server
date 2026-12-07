# Federation

This document covers how fast-chat-server talks to other Matrix servers (the Server-Server API). It is written for backend developers working on the code. The code is the source of truth; file references are relative to `src/fast_chat_server/` unless they start with `tests/` or `docs/`.

The intended deployment is one server per department (for example `eng.corp.example` and `sales.corp.example`) federating with each other. Open federation with the public Matrix network is not a goal (see `docs/PLAN.md`).

## Where the code lives

| File | Role |
| --- | --- |
| `federation/service.py` | `FederationService`: builds and holds the pieces below |
| `federation/client.py` | `FederationClient`: server discovery, `X-Matrix` signing, outgoing requests |
| `federation/auth.py` | `federation_origin`: authenticates incoming requests |
| `federation/keyring.py` | `KeyRing`: other servers' signing keys, signature checks |
| `federation/inbound.py` | `InboundHandler`: checks and stores incoming PDUs and EDUs |
| `federation/outbound.py` | `OutboundSender`: per-destination delivery of local events and EDUs |
| `federation/membership.py` | `MembershipHandler`: join, leave and invite handshakes (both sides) |
| `federation/backfill.py` | `BackfillHandler`: fetches history from before a join |
| `api/federation/server.py` | The `/_matrix/federation/...` endpoints |
| `api/federation/version.py` | `GET /_matrix/federation/v1/version` |
| `api/federation/media.py` | `GET /_matrix/federation/v1/media/download` and `/thumbnail` ([`media.md`](media.md#media-across-servers)) |
| `federation/multipart.py` | The two-part `multipart/mixed` body of federation media responses |
| `api/keys.py` | `GET /_matrix/key/v2/server` |

Room event logic shared with the client API (persisting, state, auth rules, state resolution) lives in `services/events.py`, `services/state.py` and `core/`.

## Wiring and lifecycle

`MatrixServer.__init__` (`app.py`) creates `self.federation = FederationService(self)`. The service constructs one each of `FederationClient`, `KeyRing`, `InboundHandler`, `OutboundSender`, `MembershipHandler` and `BackfillHandler`. The components reach each other through `server.federation.<name>`.

- `FederationService.enabled` is `settings.federation.mode != "disabled"`.
- `MatrixServer.startup()` calls `federation.start()`, which starts the outbound sender only when enabled. `shutdown()` calls `federation.stop()`, which cancels the sender's workers and routing tasks.
- Both run inside `MatrixServer.lifespan()`, which `install()` merges into the host app's lifespan.
- `MatrixServer.transaction()` calls `federation.outbound.on_event(event)` for every event persisted in the transaction, after commit, when federation is enabled.

`MatrixServer._mounts()` adds two sub-apps when the mode is not `disabled`: `/_matrix/key` (`api/keys.py`) and `/_matrix/federation` (version, server and media routers). Both are mounted at the host root, not under `client_prefix`, as is `/.well-known/matrix`. With `mode="disabled"` the federation paths return 404 (`tests/integration/test_app.py::test_federation_disabled_hides_federation_paths`).

## Settings

`FederationSettings` in `settings.py` (environment variables use `FCS_FEDERATION__...`):

| Field | Default | Meaning |
| --- | --- | --- |
| `mode` | `"allowlist"` | `allowlist`, `open` or `disabled` |
| `allowlist` | `[]` | Server names allowed in `allowlist` mode; each is validated with `parse_server_name` |
| `public_host` | `None` | Value served as `m.server` in `/.well-known/matrix/server`; `Settings.federation_public_host` falls back to `<host>:<port or 443>` of `server_name` |
| `servers` | `{}` | Static routes, server name to base URL; skips discovery |
| `retry_initial_seconds` | `5.0` | First retry delay for an unreachable destination |
| `retry_max_seconds` | `3600.0` | Retry delay cap |

`FederationSettings.allows(server_name)` returns `False` in `disabled` mode, `True` for any name in `open` mode, and otherwise checks the allowlist. It is checked on every outgoing request (`FederationClient.request`), on every incoming request (`federation_origin`, which returns 403), before starting an outbound worker, when picking backfill servers, and before sending a remote invite. `allowlist` mode with an empty list mounts the endpoints but allows nobody.

Related top-level settings: `signing_key` / `signing_key_path` (without them an ephemeral key is generated with a warning, and remote servers will reject this server's events after a restart), `key_validity_period_ms` (default 24 h) and `old_verify_keys` (retired keys, by key ID, each with `key` and `expired_ts`; `fcs retire-key <key file>` prints an entry).

## Discovery and outgoing requests (`client.py`)

`FederationClient.base_url(server_name)` decides where to send requests:

1. `federation.servers[server_name]`, if set (trailing `/` stripped). Never cached.
2. A cached result younger than `DISCOVERY_TTL_S` (3600 s).
3. If the name has an explicit port or is an IP literal: `https://<host>:<port or 8448>`.
4. Otherwise `GET https://<host>/.well-known/matrix/server` (10 s timeout). A string `m.server` becomes `https://<delegated host>:<port or 8448>`.
5. Otherwise `https://<host>:8448`.

SRV records are not consulted. The result of steps 3 to 5 is cached for an hour, including the fallback after a failed well-known lookup.

`FederationClient.request(method, destination, path, ...)`:

- Raises `FederationError` if `allows(destination)` is false or the destination is this server.
- Signs the request with `authorization()`: a JSON object of `method`, `uri` (path plus query string), `origin`, `destination` and `content` (if any) is signed with the server's key, giving `X-Matrix origin="...",destination="...",key="ed25519:...",sig="..."`. `signed=False` skips this (used for key fetches).
- Sends canonical JSON through `server.http` (an `httpx.AsyncClient`; tests replace its transport). Request signing and bodies use non-strict canonical JSON, because a transaction can carry PDUs of room versions 1–5 with floats or large integers; for anything else the bytes are the same.
- Opens a client tracing span `federation <METHOD> <endpoint>` and injects the trace context into the headers (`tracing.inject`).
- Records `fcs_federation_outgoing_requests{destination,endpoint,result}` and `fcs_federation_outgoing_request_duration_seconds{destination,endpoint}`. `endpoint_label()` keeps the first five path segments (`/_matrix/federation/v1/send`), so IDs don't end up in labels. `result` is the HTTP status or `error`.
- Raises `FederationError(destination, message, status, body)` on transport errors and on any non-200 response. `FederationError.errcode` reads the Matrix `errcode` from the body.

`get_json`, `put_json` and `post_json` are thin wrappers. `stream(destination, path, ...)` makes the same signed `GET` but yields the response with its body unread, whatever its status (used for federation media). `q()` percent-encodes a path segment.

## Authenticating incoming requests (`auth.py`)

Every federation endpoint except `/v1/version` depends on `Origin` (`federation_origin`):

1. No `Authorization` header: 401.
2. The URI is rebuilt from the raw path plus query string; the body, if any, must be JSON (400 otherwise).
3. Each `Authorization` header is parsed with `parse_x_matrix` (scheme `X-Matrix`, quoted or bare `name=value` pairs, names lower-cased). Headers without `origin`, `key` or `sig`, or with an invalid origin, are skipped.
4. A `destination` other than our server name is skipped ("wrong destination"). A missing `destination` is accepted.
5. If `allows(origin)` is false: 403 immediately.
6. The request object is rebuilt and checked with `KeyRing.verify_json` (non-strict, like the sender's signing).
7. On success, `outbound.retry_now(origin)` is called (a server that contacts us is up, so stop backing off from it) and the origin is returned.

If no header verifies, the response is 401 with the last error.

## Signing keys (`keyring.py`, `api/keys.py`)

Our key endpoint, `GET /_matrix/key/v2/server`, returns `MatrixServer.signed_server_keys()`: `server_name`, `valid_until_ts` (now plus `key_validity_period_ms`), the current key in `verify_keys`, the retired keys from the `old_verify_keys` setting (each with its `expired_ts`), signed with the current key. An `old_verify_keys` entry with the current key's ID is left out. Other servers accept an old key for events whose `origin_server_ts` is before its `expired_ts`; our own keyring does the same for our retired keys. See "Rotating the signing key" in `configuration.md`.

`KeyRing.get_key(server_name, key_id, at_ts=None)` returns a key valid at `at_ts` (default now):

1. Our own server name: our current key, or a key from `old_verify_keys` whose `expired_ts` is at or after `at_ts`; otherwise `KeyNotFoundError`. Our own keys are never fetched.
2. The in-memory cache, if the cached validity covers `at_ts`.
3. The `remote_server_keys` table, if the row was fetched less than `MAX_CACHE_MS` (24 h) ago and `expired_ts or valid_until_ts` covers `at_ts`.
4. Otherwise `_fetch()`: an unsigned `GET /_matrix/key/v2/server` to the server itself, at most once per `MIN_REFETCH_MS` (60 s) per server. Fetch errors are logged, and the lookup ends with `KeyNotFoundError`; a response that fails `store_keys()` raises `SignatureError`.

`store_keys()` checks that `server_name` matches, that the response is signed by at least one of its own `verify_keys`, and verifies those signatures. `valid_until_ts` is capped at now plus 7 days. Keys from `old_verify_keys` are kept with their `expired_ts`. The in-memory cache is updated at once; the database write runs as a background task, because the caller may be inside a write transaction (co-signing an invite) and SQLite has a single writer. There is no notary (perspective) server support: keys always come from the server itself.

`verify_json(obj, server_name, at_ts=None, strict=True)` requires at least one valid `ed25519:` signature by `server_name`.

`verify_event(event, version)` checks a PDU:

- Signatures are checked on the redacted event (without `event_id`), by the sender's server and, for `m.room.member` events with `join_authorised_via_users_server` in room versions with restricted joins, by that user's server too. Keys must be valid at `min(origin_server_ts, now)`. Canonical JSON is strict only from room version 6 (`strict_canonicaljson`), for signatures and the content hash alike.
- If the content hash doesn't match, the redacted event is returned and stored instead (the spec's rule); a warning is logged.

## Incoming PDUs (`inbound.py`)

`InboundHandler.verified(pdu, version)` runs `parse_pdu` and then `KeyRing.verify_event`. It raises `PduError` or `SignatureError`. `parse_pdu` checks the required keys (`REQUIRED_KEYS`), that `prev_events` and `auth_events` are lists of strings, `content` is an object, `room_id`, `sender` and `type` are strings, `depth` and `origin_server_ts` are integers and `sender` is a valid user ID; it encodes the event as canonical JSON for the room version (non-strict in versions 1–5; a float in a v6+ room is a `PduError`), requires at most `MAX_EVENT_BYTES`, and computes the `event_id`, ignoring any `event_id` sent.

`handle_pdu(origin, event, version)` takes an in-process `asyncio.Lock` per room (`_room_locks`) and calls `_process()`, inside a `federation.handle_pdu` span. The steps, in order:

1. **Already known**: return.
2. **Room**: if there is no `Room` row, `PduError("this server is not in the room")`.
3. **Missing auth events**: each is fetched from `origin` with `GET /v1/event` (`fetch_event`, which re-verifies the event and its ID) and stored as an outlier with `store_outliers()`. Fetch failures are logged and skipped.
4. **Missing prev events**: `_get_missing_events()` posts to `/v1/get_missing_events` with our forward extremities as `earliest_events`, the event as `latest_events`, `limit` 20 and `min_depth` 0. Returned events are verified and processed oldest first through `_process(..., fetch_missing=False)` (no recursion). Failures are logged.
5. **Prev events without state**: for each prev event still missing, and each one we hold only as an outlier (for example fetched as an auth event in step 3, so outside the DAG), `_state_after_remote()` asks `GET /v1/state_ids?event_id=...`, fetches the state, auth chain and the prev event itself as outliers, and computes the state after that prev event. If that request fails, the PDU fails with `PduError` (reported for that PDU in the `/send` response).
6. **State before the event** (inside a write transaction, room row locked): the state after each prev event (for a prev handled in step 5, the remote state) is combined with `StateStore.resolve`. If there is no state at all: `PduError`.
7. **Auth** (`_auth_reason`): every auth event must be known and not rejected, unique per `(type, state_key)` and of a type allowed by `auth_types_for_event`; the event must pass `check_auth_rules` against its own auth events and against the resolved state. If not, the event is **rejected**: stored with `rejected_reason`, then `PduError("rejected: ...")` is raised.
8. **Soft failure**: an accepted event is checked again against the room's current state. If that fails it is stored with `soft_failed=True`.

`EventService.persist_federated` (`services/events.py`) stores the result. Only accepted, non-soft-failed events move forward extremities and current state, apply redactions and wake `/sync`. Rejected and soft-failed events are stored but not shown. Membership rows are written for every non-rejected member event, including outliers and soft-failed ones.

`store_outliers(room, events, origin)` stores events with `state_before=None` (known, but outside the DAG), oldest first, each checked against its own auth events only (failures are stored as rejected). When `origin` is given it fetches missing auth events one level deep.

Network calls (steps 3 to 5) run outside write transactions. The room lock is per process; across processes the `Room` row lock taken by `get_room(..., lock=True)` is what serialises writers.

### EDUs

`handle_edu(origin, edu)` handles two types and ignores others (and any EDU whose `content` is not an object). EDUs are best effort: malformed ones (a `user_id` that isn't a valid user ID, fields of the wrong type) are ignored, and `send_transaction` logs and skips any EDU that raises, so they never fail the PDUs in the same transaction.

| EDU | Accepted when | Effect |
| --- | --- | --- |
| `m.typing` | `user_id` is on `origin` and joined to the room | `TypingTracker.set_typing(..., 30_000, remote=True)` (fixed 30 s timeout) |
| `m.receipt` | per user: on `origin`, joined, has a non-empty `event_ids` list; type `m.read` only (private receipts never leave their user's server) | `UserDataService.set_receipt(...)` with the last event ID and `thread_id`, `remote=True` |

`remote=True` stops the change from being sent back out over federation.

## Endpoints (`api/federation/server.py`)

All are under `/_matrix/federation` and require `X-Matrix` auth, except `/v1/version`. `_require_in_room(origin, room_id, at_event=None)` means: 404 if the room is unknown; allowed if a user of the origin server is joined to the room now; for reads about one event (`at_event`: `/event`, `/state_ids`, `/state`, `/event_auth`), also allowed if one was joined in the state before or after that event, so a server that left can read the history it was part of and nothing after; 403 otherwise. `/backfill` and `/get_missing_events` need a member joined now. History visibility is not checked.

| Endpoint | Behaviour |
| --- | --- |
| `PUT /v1/send/{txn_id}` | Transaction of PDUs and EDUs, see below |
| `GET /v1/event/{event_id}` | One event; `_require_in_room` at that event; 404 if unknown |
| `GET /v1/state_ids/{room_id}?event_id=` | IDs of the state **before** the event plus its auth chain (minus state); 404 if the event is unknown or in another room, or the state there is unknown (outliers) |
| `GET /v1/state/{room_id}?event_id=` | Same, as full PDUs (`pdus`, `auth_chain`) |
| `GET /v1/event_auth/{room_id}/{event_id}` | Auth chain of the event |
| `GET /v1/backfill/{room_id}?v=...&limit=` | Breadth-first walk over `prev_events` starting at (and including) the `v` events; outliers skipped; `limit` defaults to 10, clamped to 1..100 |
| `POST /v1/get_missing_events/{room_id}` | Walks back from the prevs of `latest_events`, stopping at `earliest_events`; `limit` defaults to 10, max 50; sorted by depth then stream order; `min_depth` is ignored |
| `GET /v1/make_join/{room_id}/{user_id}?ver=` | Join template, see `make_membership`; `ver` defaults to `["1"]` |
| `PUT /v2/send_join/{room_id}/{event_id}` | See `send_membership`; only v2 exists |
| `GET /v1/make_leave/{room_id}/{user_id}` | Leave template |
| `PUT /v2/send_leave/{room_id}/{event_id}` | Returns `{}` |
| `PUT /v2/invite/{room_id}/{event_id}` | See `on_invite` |
| `GET /v1/query/directory?room_alias=` | Our own aliases only (404 otherwise); returns `room_id` and `servers` (us first, then other joined servers) |
| `GET /v1/query/profile?user_id=&field=` | Our own users only (404 otherwise); `field` narrows the result (`{}` if absent) |
| `GET /v1/version` | Server name and version; no auth |

### `/send` and transaction dedup

`send_transaction`:

1. `pdus` and `edus` must be lists (else 400 `M_BAD_JSON`) of at most 50 and 100 (`MAX_PDUS`, `MAX_EDUS`; else 400 `M_TOO_LARGE`).
2. Deliveries of one `(origin, txn_id)` are handled one at a time (`InboundHandler.transaction_lock`). If it is in `federation_inbound_txns`, the stored response is returned without processing anything.
3. Each PDU for a room we accept PDUs for (`InboundHandler.accepts_pdus_for`: we have a `Room` row and the room is not blocked) is verified and passed to `handle_pdu`; other PDUs are dropped silently. `PduError` and `SignatureError` become `{"error": ...}` in the per-event results; everything else gets `{}`. `fcs_federation_pdus_received{origin,result}` counts `accepted` and `rejected`.
4. Each EDU object goes to `handle_edu`; non-objects are skipped and an EDU that raises is logged.
5. The response `{"pdus": {...}}` is stored with the transaction ID and returned. If another worker stored the same transaction meanwhile (the lock is per process), the insert's conflict is ignored: handling PDUs is idempotent.

The response is stored only after processing finishes, so an exception part-way leaves no record and the sender's retry is processed again (already known events are skipped in step 1 of `_process`). Stored transactions older than a day (`TXN_RETENTION_MS`) are deleted, at most once an hour per process, after a transaction is stored.

## Outgoing delivery (`outbound.py`)

`OutboundSender` delivers local events (sender on this server) to the other servers in a room.

**Routing.** `on_event(event)` (called after each commit) ignores events from other servers and spawns `_route()`. That computes destinations from the room's current joined members (`servers_in_room`) and, for member events, adds the target's server so that kicked or banned users' servers learn about it. Each new destination gets a `federation_destinations` row with `last_stream = <event's stream position> - 1`, then its worker is woken.

**Durable progress.** `federation_destinations.last_stream` is the local stream position the destination has received. The worker does not queue events; it queries `_pending_pdus(destination, last_stream)`: local, non-outlier, non-rejected events after that position, in rooms where a user of the destination is joined now or whose event is a membership of one of its users, ordered by stream position, at most 50. If fewer than 50 are found, the new position is the main stream position read *before* the query (positions become visible in order, so every event at or below it is committed and was seen; reading it afterwards could skip an event committed in between); otherwise the last event's. A worker that starts for a destination with no row yet (the first thing queued for it was an EDU) creates the row at the current position, so it is not sent the room's history. After a restart, `start()` starts a worker for every row in the table, so missed events are sent in order.

**Workers.** One `asyncio` task per destination (`_worker`), woken by an `asyncio.Event`. Per loop:

1. Read the destination row. If `retry_after_ts` is in the future, wait for it or for a poke from `retry_now`.
2. Collect pending PDUs and up to 100 queued EDUs.
3. Nothing to send: advance `last_stream` if the stream moved, and sleep.
4. `PUT /_matrix/federation/v1/send/{txn}` with `origin`, `origin_server_ts`, `pdus` and `edus`. Transaction IDs come from a counter seeded with the start time in milliseconds.
5. On `FederationError`: the EDUs go back to the front of the queue, except `m.typing` (stale by the next attempt); `failures += 1`, delay `min(retry_initial_seconds * 2 ** (failures - 1), retry_max_seconds)`, set `retry_after_ts`, mark the destination as backing off (`fcs_federation_destination_backing_off` = 1) and loop.
6. On success: reset failures and `retry_after_ts`, advance `last_stream`, update `fcs_federation_pdus_sent` / `fcs_federation_edus_sent`, set the gauge to 0.

**retry_now(destination, force=False).** Clears the in-memory backing-off flag, pokes the worker and makes sure it runs. Without `force` it does nothing unless the destination is backing off; inbound auth calls it on every authenticated request. `force=True` is used by the admin retry endpoint.

**EDUs.** `send_edu(room_id, type, content)` puts the EDU in an in-memory deque (max 500 per destination) for every server joined to the room. EDUs are not persisted: they are lost on restart. Receipts taken for a transaction that fails are re-queued; typing notifications are dropped. Typing (`services/ephemeral.py`, `TypingTracker`) and public `m.read` receipts (`UserDataService.set_receipt`) are sent this way.

**wait_idle(timeout).** Test helper: waits until routing tasks are done and no destination has a pending wakeup or queued EDUs, ignoring destinations that are backing off. `FederationNetwork.settle()` in `testing/harness.py` uses it.

## Membership handshakes (`membership.py`)

`FEDERATION_ROOM_VERSIONS` is every known numeric room version from 3 up (3 to 11 today). Versions 1 and 2 use a different event ID format and are refused with `M_INCOMPATIBLE_ROOM_VERSION`. Rooms are only created with versions 10 and 11.

### Joining a remote room

`RoomService.join()` (`services/rooms.py`) resolves a remote alias with `resolve_remote_alias()` (`GET /v1/query/directory`; 404 if the request fails, 502 if the answer has no `room_id`; the returned `servers`, or the alias's server if there are none, are added to the hints), checks `ensure_not_blocked`, and calls `_remote_join_servers()`. If no local user is joined, candidates are the `server_name` hints, the inviter's server (if there is a pending invite) and the room ID's server. `join_remote()` tries each:

1. `_membership_template()`: `GET /v1/make_join` with `ver` set to `FEDERATION_ROOM_VERSIONS`; the version and template (room, sender, state_key, type, membership) are checked.
2. `_sign_template()`: drops `signatures`, `hashes`, `unsigned`, `event_id`, `origin`; merges the user's profile into `content`; sets `origin_server_ts`; hashes and signs.
3. `PUT /v2/send_join`.
4. `_complete_join()`: verifies the returned event (it may carry the resident server's signature for restricted joins), the `state` and `auth_chain` PDUs; requires a create event; creates the `Room` row if missing; stores state and chain as outliers; checks the join against the returned state; and persists it with that state as `state_before`. On commit, `on_event` sends our join to the other servers in the room.

A 403 from the last candidate becomes 403 for the client; other failures 502.

The resident side is `make_membership()` (user must be on `origin`, a local user must be joined, not blocked for joins, version must be in `ver`, adds `join_authorised_via_users_server` for restricted rooms when the user is not invited; the event is built with `prepare_event` and the transaction rolled back) and `send_membership()` (404 if the room is unknown; for joins, the same checks as `make_membership`: not blocked, and 404 unless a local user is joined; then it verifies the event (400 `M_BAD_JSON` if that fails), checks it is a `kind` membership of a user on `origin` for themselves (400 `M_INVALID_PARAM` otherwise), co-signs if the authorising user is local, runs it through `handle_pdu` and returns 403 if rejected). For joins it returns the state before the join and the auth chain, with `members_omitted: false`.

### Leaving and rejecting invites

A local leave from a room where local users are still joined is an ordinary event, delivered by the outbound sender. `leave_remote()` is used only when this server is not in the room (rejecting an invite): `make_leave`, sign, `send_leave`, then `_store_local_membership()`. If no server can be reached, the invite is deleted from current state locally so the user is not stuck with it.

### Invites

Local to remote: `RoomService._send_membership()` checks `allows()` for the invitee's server and calls `EventService.create_event(..., cosign=invite_remote)`. `invite_remote()` sends `PUT /v2/invite` with the event, `room_version` and `invite_room_state` (stripped `INVITE_STATE_TYPES` events plus the inviter's member event), checks the event ID did not change and that the invitee's server signed it, and returns the co-signed event, which is then stored. This network call happens inside the write transaction that persists the invite.

Remote to local: `on_invite()` checks the room version, `ensure_not_blocked`, verifies the event and that it is an invite from `origin` for a user of ours who exists, then co-signs it. If no local user is joined, the invite is stored with `_store_local_membership()` (creates a `Room` row if needed, stores the event as an outlier with `invite_room_state` in `unsigned`, and puts it in current state) so the invitee sees it in `/sync`.

## Backfill (`backfill.py`)

A server that joins over federation gets the room's state but no timeline. `SyncService.messages()` (`services/sync.py`) triggers backfill when paginating backwards (`dir=b`), without `to`, the page has no `end` (history ran out locally), and `BackfillHandler.has_more()` is true; it then re-reads the page. So that clients page back at all, `/sync` marks the timeline of a newly joined room (or any room in an initial sync) `limited` when its first event is not the create event (`SyncService._joined_room`).

- **Frontier** (`frontier()`): up to 5 timeline (non-outlier) events whose prev events are not in the timeline, oldest first. Empty once the create event is in the timeline.
- **Servers** (`_servers()`): other servers with joined members that `allows()`, the room ID's server first.
- **Request**: `GET /v1/backfill` with `v=<frontier>` and `limit = limit + len(frontier)` (the remote includes the `v` events). The requested `limit` is clamped to 1..100. The first server that yields new events wins.
- **Verification**: each PDU through `verified()`; events for other rooms are dropped; missing auth events are fetched and stored as outliers; each event is checked against its own auth events only (failures stored as rejected).
- **Storage**: under the room lock and one transaction, positions are allocated from the `backfill` stream and stored negated, the oldest getting the lowest. `/messages` orders by stream position, so they read as older than everything else; `/sync` never returns them. Backfilled events do not change current state or forward extremities and are never sent to other servers.
- **Outliers**: an event already stored as an outlier (from the join state) is moved into the timeline with `outlier=False` and a backfill position.
- **Redactions**: `_apply_redactions()` applies redactions in the batch and stored redactions whose target just arrived.
- **Retry delay**: if no server returned anything new, `has_more()` returns false for that room for `RETRY_EMPTY_SECONDS` (60 s), in memory.

Limitations: history stops at the first gap that cannot be filled; gaps in the middle of the timeline (after a partition healed through `/state_ids`) are not filled; the state before a backfilled event is not computed.

## Blocked rooms

An admin `shutdown_room` adds a `BlockedRoom` row and makes local members leave. `RoomService.ensure_not_blocked()` raises 403 and is checked, for federation, in:

- `on_invite` (incoming invites to local users);
- `make_membership` and `send_membership` for joins (not for leaves);
- `/send`: PDUs for a blocked room are dropped (`accepts_pdus_for`);
- `RoomService.join()` before a remote join, and `change_membership()` for invite, join and knock.

## Walk-through: alice on eng invites carol on sales, carol joins, they chat

1. Alice creates a room with `invite=[carol]`. `RoomService._send_membership` sees a remote invitee, checks `allows("sales.corp.example")` and calls `EventService.create_event(..., cosign=MembershipHandler.invite_remote)`.
2. `invite_remote` sends `PUT /v2/invite/...` to sales. Discovery (`FederationClient.base_url`) finds sales; the request is signed by `FederationClient.authorization`.
3. On sales, `federation_origin` verifies the `X-Matrix` header; `KeyRing.get_key` fetches eng's `/_matrix/key/v2/server` the first time. `MembershipHandler.on_invite` co-signs and, as no sales user is in the room, stores the invite with `_store_local_membership`.
4. Back on eng, the co-signed invite is checked and persisted. After commit, `OutboundSender.on_event` → `_route` registers sales (the invite's target server) and wakes its worker, which sends the invite in a `/send` transaction. Sales already has it, so `_process` returns early.
5. Carol's `/sync` shows the invite with its stripped state.
6. Carol joins. `RoomService.join` → `_remote_join_servers` (eng, from the invite sender and the room ID) → `MembershipHandler.join_remote`: `GET /v1/make_join` (eng: `make_membership`), `_sign_template`, `PUT /v2/send_join` (eng: `send_membership` → `InboundHandler.handle_pdu`, which persists the join and returns state and auth chain).
7. Sales runs `_complete_join`: verify, `store_outliers`, `_auth_reason`, `persist_federated`. After commit, `on_event` routes carol's join to eng, which already has it.
8. Alice sends a message: `create_event` → commit → `on_event` → `_route` → eng's worker → `_pending_pdus` → `PUT /v1/send/{txn}`. On sales, `send_transaction` → `verified` → `handle_pdu` → `_process` (prev event known, state resolved, auth and soft-failure checks) → `persist_federated`, which updates current state and wakes `/sync`.
9. Carol replies: the same path from sales to eng.
10. Carol types: `TypingTracker.set_typing` → `send_edu` → the next transaction from sales carries an `m.typing` EDU → eng's `handle_edu`.
11. If carol paginates `/messages` back past her join, `BackfillHandler.backfill` fetches older events from eng.

`tests/integration/test_federation.py::test_invite_join_and_chat` runs this flow.

## Operations

### Configuring two departments

From the README: each department runs its own server with the other in its allowlist.

```python
Settings(
    server_name="eng.corp.example",
    signing_key_path="/secrets/signing.key",
    federation={
        "allowlist": ["sales.corp.example"],
        # Optional: skip discovery for servers you know the address of.
        "servers": {"sales.corp.example": "https://matrix.sales.corp.example"},
    },
)
```

Checklist:

- Set a persistent signing key on each server.
- Each server must be reachable at what discovery yields: a `federation.servers` entry on the peer, or `/.well-known/matrix/server` on `https://<server_name>` (served by us from `federation.public_host`), or port 8448.
- `/_matrix/federation`, `/_matrix/key` and `/.well-known/matrix` must be routed to the app at the host root, even if the client API is under a prefix.

### Monitoring

| Signal | Meaning |
| --- | --- |
| `fcs_federation_outgoing_requests{destination,endpoint,result}` | Outgoing requests; `result` is the status or `error` |
| `fcs_federation_outgoing_request_duration_seconds` | Latency per destination and endpoint |
| `fcs_federation_pdus_received{origin,result}` | PDUs from `/send`, `accepted` or `rejected` |
| `fcs_federation_pdus_sent{destination}`, `fcs_federation_edus_sent{destination}` | Delivered PDUs and EDUs |
| `fcs_federation_destination_backing_off{destination}` | 1 while deliveries fail |
| `fcs_events_persisted{source="federation"\|"backfill"}` | Events stored from other servers |

The admin API (`/_fcs/admin/v1`) has `GET /federation/destinations` (per destination: `last_stream`, `stream_lag`, an upper bound on unsent positions, `failures`, `retry_after_ts`, `backing_off`) and `POST /federation/destinations/{destination}/retry` (resets failures and retries now). `GET /server` includes destination and failing-destination counts. Tracing spans: `federation <METHOD> <endpoint>` (outgoing), the incoming request span, and `federation.handle_pdu`.

### Troubleshooting

- **401 "Federation auth failed"**: the receiver could not verify our signature, often because our key changed (ephemeral key after a restart) or our `/_matrix/key/v2/server` is unreachable. Unknown key IDs are refetched at most once a minute, and cached keys are trusted for up to 24 h.
- **403 "Federation with your server is not allowed"**: the peer's allowlist.
- **"federation with this server is not allowed"** in logs: our allowlist.
- **Backing off**: check `/federation/destinations`. Delays double up to `retry_max_seconds`; any request from the peer, or the admin retry, resumes delivery.
- **Wrong address**: discovery results are cached for an hour per process; use `federation.servers` to pin an address.
- **Rejected PDUs**: the `/send` response carries an `error` per event, and they are counted as `rejected`. Look for `missing auth event` and `could not fetch` lines in the receiver's log.

## Known limitations

- No SRV lookups; no notary key servers. Key rotation is manual (`old_verify_keys` setting).
- Only `m.typing` and `m.receipt` EDUs. No presence, to-device or device-list EDUs. Outgoing EDUs are in memory only.
- Room versions 1 and 2 cannot be joined over federation.
- Gaps in the middle of a timeline are not backfilled; backfilled events are checked against their auth events only.
- Remote media is fetched only through `/_matrix/federation/v1/media/download` (spec v1.11) and the deprecated `/_matrix/media/v3/download` fallback; thumbnails are never requested from other servers (the original is fetched and kept). See [`media.md`](media.md#media-across-servers).
- Typing and room locks are per process.

## Tests

- `tests/integration/test_federation.py`: invite, join and chat with EDUs; join by remote alias and invite rejection; uninvited join refused; catch-up after a partition; identical state resolution on both sides after a conflict; bans; agents with remote users; queued events surviving a restart.
- `tests/integration/test_federation_backfill.py`: history backfilled after a join, origin down, tampered history not shown, `/sync` marks the gap after a federated join.
- `tests/integration/test_federation_fixes.py`: one regression test per fixed bug (#17–#28); `tests/unit/core/test_old_room_versions.py`: floats and large integers in room versions 1–5, `m.room.aliases`.
- `tests/integration/test_security.py`: federation reads need a joined member; shut-down rooms stay closed to `make_join`/`send_join` and `/send`.
- `tests/integration/test_admin.py`: `test_federation_destinations`, `test_retry_after_restart`.
- `tests/integration/test_app.py`: federation version endpoint, disabled mode, settings. `tests/integration/test_observability.py`: federation spans and metrics.
- Unit tests cover the building blocks used here (`tests/unit/core/`: signing spec vectors, auth rules, state resolution, redaction). Apart from `parse_pdu` in `test_old_room_versions.py` and `federation/multipart.py` in `tests/unit/test_multipart.py`, there are no unit tests for the `federation/` package itself. Federation media is tested in `tests/integration/test_federated_media.py`.

`fast_chat_server.testing.harness.FederationNetwork` runs several servers in one process through a `RoutingTransport`, with `partition()`, `heal()` and `settle()`. Its servers default to `mode="open"` and fast retries (0.05 s to 0.2 s).
