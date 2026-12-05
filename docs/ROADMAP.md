# Roadmap

What fast-chat-server does not do yet, what it does only partly, and what to
build next. Phases 0 to 3 of the [plan](PLAN.md) are done, and so are the first
Phase 4 items (backfill, the admin API, metrics and tracing). This page is the
list that remains.

Items are grouped by priority. Each says what is missing today, where in the
code it lives, and roughly what done looks like.

## Known bugs

Found while writing these docs by reading the code. Items marked *(checked)*
were confirmed by reading the code paths end to end; the rest are likely but
need a failing test first. Each is tracked as a GitHub issue labelled `bug`
(numbers in brackets). Fix them before the Priority 1 work, or alongside it:
most are small.

### Security and access control

- **Private read receipts are sent to everyone** *(checked)*. (#5) `/sync` returns
  every receipt row in the room, including other users' `m.read.private`
  (`services/sync.py`, `_joined_room`). They must go only to their owner.
- **A shut-down room can be rejoined over federation** *(checked)*. (#6)
  `make_join` checks `ensure_not_blocked`, but `send_join`
  (`federation/membership.py`, `send_membership`) does not, so a remote server
  that skips `make_join` gets in. Inbound `/send` doesn't check either.
- **Access tokens without a refresh token never expire** *(checked)* (#7)
  (`expires_ts` is NULL in `AuthService.issue_tokens`). Together with groups
  being checked only at login, a user removed from GitLab keeps access, admin
  rights included, until an admin logs them out.
- **Login tokens and SSO state can be redeemed twice in a race.** (#8)
  `consume_login_token` and `SsoService.finish` read then delete the cache
  entry; use an atomic get-and-delete (`GETDEL` on Redis).
- **Concurrent refreshes of one refresh token** (#9) can both succeed instead of
  triggering reuse detection (`AuthService.refresh` reads `next_token_id`
  without a row lock).
- **Logging in with an existing `device_id`** (#10) keeps that device's old tokens.
- **The SSO redirect allowlist uses `fnmatch`**: (#11) `https://ui.example*` also
  matches `https://ui.example.evil.test`. Patterns should end in `/*`.
- **Admin search** (#12) passes `%` and `_` through to `LIKE` unescaped.
- **Any joined member can publish a room** (#13) in the room directory
  (`PUT /directory/list/room/{roomId}` has no power level check).
- **`/rooms/{roomId}/event/{eventId}` and `/context`** (#14) can return rejected,
  soft-failed or outlier events (no `visible_event()` filter).
- **Federation `/event` and `/state`** (#15) only check that the origin once had a
  member in the room.
- **The metrics bearer token check** (#16) may answer 500 rather than 401 for a
  non-ASCII `Authorization` header (`hmac.compare_digest` on `str`).

### Event graph and federation

- **More than 10 forward extremities lose tips** *(checked)*. (#17) A local event
  references at most 10 (`MAX_PREV_EVENTS`), but `_persist` deletes all of the
  room's extremities (`services/events.py`).
- **Room versions 3 to 5 over federation**: (#18, #19) PDUs are parsed with strict
  canonical JSON, which rejects floats and large integers that those versions
  allow, and the error escapes as something other than `PduError`. The
  `m.room.aliases` auth rule for versions 1 to 5 is also missing.
- **Redactions from the original event's server** (#20) are not honoured (only the
  same sender or the redact power level).
- **A failed `/state_ids` request or a malformed `user_id` in an EDU** (#21, #22) makes the
  whole inbound `/send` fail with 500 (`federation/inbound.py`).
- **Duplicate inbound transactions** (#23) are processed twice when they arrive
  concurrently; `federation_inbound_txns` is never pruned.
- **Outbound EDUs are dropped** (#24) when the transaction carrying them fails
  (`federation/outbound.py`).
- **A new destination may be sent a room's whole local history**, (#25) if its
  sender starts before the destination row exists (`last_stream=0`).
- **Possible skipped PDUs on Postgres**: (#26) `_pending_pdus` reads the stream
  position in a second query when fewer than 50 events are pending; under READ
  COMMITTED an event committed in between could be marked sent. Unconfirmed.
- **No old signing keys**: (#27) `old_verify_keys` is always empty, so rotating the
  key breaks verification of earlier events.
- **Remote alias lookups** return our own server in `servers`, not the servers
  the remote directory named (#47).
- **The outlier fallback in `inbound.py`** (#28) (state before a `prev_event`) can
  never help: it returns `None` in the same cases as the first lookup.

### Agents

- **`on.event` triggers can be ignored**: (#29) the "event received" prompt is only
  added when history doesn't already end in a user message.
- **Approvals**: (#30 to #34) a notice that failed to send is still stored with an empty
  event ID; a resumed run cancelled at shutdown can't be approved again; resumed
  runs lose the per-run instructions; approvals ignore `trust_remote_users`; a
  plain "yes" in a thread can count as a reply to the approval notice.
- **Agent metrics** (#35, #36) count approval runs twice and include the human wait in
  the duration. `fcs_events_persisted_total` counts federated events before the
  accept/reject decision, and backfilled events that were already stored.

### Operations

- **The Docker image's default SQLite path is not writable** *(checked)*: (#37) it
  resolves to `/app/fcs.db`, but only `/data` belongs to the `fcs` user. Default
  `FCS_DATABASE_URL` to `/data` in the Dockerfile.
- **`fcs run --workers`** (#38) is accepted (hidden) but ignored *(checked)*.
- **A failed startup leaks** (#39) the database, bus and HTTP client
  (`MatrixServer.startup` has no cleanup after the bus is created).
- **`matrix.agents` must be first touched before `install()`**, (#40) since the
  runtime registers a router; the README only says "before the app starts".
- **The media file is written before its database row**, (#41) so a failed upload
  leaves an orphan file; uploads are buffered in memory; no per-user quota.
- **Bad input gives 500s**: (#42) non-integer typing `timeout` or user directory
  `limit`, malformed upload `Content-Length`, `initial_state` items without
  `type`, a token response without `id_token`.
- **Small things**: (#43 to #46, #48) `PUT /state/m.room.member` answers 400 with `M_FORBIDDEN`;
  the redact endpoint compares `room_version == "11"` instead of using
  `redacts_in_content`; the remote media error still says "(Phase 2)";
  `publicRooms` counts the total after the limit; `/forget` is a no-op; the
  `api/metrics.py` and `storage/models.py` docstrings are out of date.

## Priority 1: before a real department relies on it

These are about safety and confidence rather than features. A pilot with
friendly users can run without them; a production rollout should not.

### Client rate limiting

**Today:** nothing limits how often a client can send messages, create rooms,
upload media, log in or join. Only agents are rate limited (per agent and room,
in `agents/runtime.py`). One buggy frontend loop can fill the database and fan
out to every federated server.

**Done looks like:** per-user and per-IP token buckets for the expensive
endpoints (send, createRoom, join, invite, upload, login), `M_LIMIT_EXCEEDED`
with `retry_after_ms`, settings for the rates, admins exempt. Buckets live on
the bus cache so they hold across workers.

### GitLab group membership re-checked after login

**Today:** `allowed_groups` and `admin_groups` are checked only when a user signs
in through GitLab (`services/sso.py`). A user removed from the GitLab group keeps
access until their tokens expire or they are logged out; with refresh tokens
that can be indefinitely. `is_admin` is stored at login the same way.

**Done looks like:** re-check groups on refresh (using GitLab's API with a
stored or service token) or on a schedule, deactivate or log out users who lost
access, update `is_admin`. This is part of the "GitLab user lifecycle sync" item
in the plan.

### Trial against a real GitLab

**Today:** SSO is tested only against the mock provider in
`testing/mock_oidc.py`, which implements what the code expects. Claim names
(`groups_direct`), scopes, token lifetimes and error responses from a real
GitLab have not been exercised.

**Done looks like:** a documented trial with a GitLab test application, fixes
for whatever differs, and the steps added to [authentication.md](authentication.md).

### Interoperability and conformance testing

**Today:** federation is tested only between two fast-chat-server instances in
process. Nothing checks it against Synapse or another homeserver, and
Complement does not run.

**Done looks like:**
- a Complement image (`Dockerfile.complement`) and a CI job running a curated
  allowlist of tests, grown over time;
- one manual or scripted federation test with a Synapse instance (join, send,
  invite, leave, backfill both ways);
- property tests for state resolution (order independence) as the plan proposes.

### Load test

**Today:** no load test has been run. Known costs: state resolution on every
inbound PDU with several forward extremities, `/sync` building responses per
user, SQLite's single writer.

**Done looks like:** a repeatable load script (for example Locust) for a
department-sized workload: a few hundred users, long-polling sync, a message
rate typical for chat, one federated peer. Record latency percentiles and the
database/CPU profile; fix the worst hotspot; document sizing guidance.

### Security review

**Today:** no independent review. Areas that deserve one: the SSO flow
(state, redirect allowlist, login tokens), token storage and refresh rotation,
X-Matrix request authentication and key fetching, event authorisation and soft
failure, media upload handling, the admin API, and the metrics endpoint.

**Done looks like:** a review against the Matrix spec's security notes and
OWASP ASVS basics, issues fixed, and dependency scanning (for example
`pip-audit`) in CI.

## Priority 2: correctness and completeness gaps

### Remote media over federation

**Today:** `services/media.py` returns 404 ("Remote media needs federation") for
any media whose server name is not ours. Images and files posted on another
department's server cannot be opened by local users.

**Done looks like:** fetch from the origin through the authenticated federation
media endpoints (`/_matrix/federation/v1/media/download`), cache on disk with
the local store, serve our own media on the same federation endpoints, respect
size limits and quarantine.

### History visibility

**Today:** every room behaves as `history_visibility: shared`
(`services/sync.py`). Members see the whole history, including events from
before they were invited, whatever the room's setting says. Users who left see
history up to their leave.

**Done looks like:** `joined`, `invited`, `shared` and `world_readable` enforced
in `/sync`, `/messages`, `/context`, `/event`, and on the federation endpoints
that return events (`/backfill`, `/event`, `/get_missing_events`), using the
state at each event.

### Gaps in the middle of the timeline

**Today:** backfill (`federation/backfill.py`) fills history backwards from the
oldest event we hold, and stops once it reaches the room's create event. If a
partition healed through `/state_ids` (the inbound PDU path gives up on fetching
a long run of missing events), the events in that hole are never fetched, and
`/messages` jumps over them silently.

**Done looks like:** record gaps when an event is accepted with unknown
`prev_events`, return a pagination token at the gap, and backfill from it when
a client paginates there.

### Backfilled events checked against auth events only

**Today:** backfilled events are checked for signatures and hashes and
authorised against their own auth events, but the state before each event is
not computed, and they never soft-fail.

**Done looks like:** compute the state before a backfilled event when its
`prev_events` are known (as inbound PDUs do) and apply the same checks.

### Multiple workers

**Today:** the database and bus are shared, but some things are per process:
- typing notifications (`services/ephemeral.py`), so users on another worker
  don't see them; the typing serial is part of the sync token, so a token from
  one worker means something else on another;
- the federation sender (`federation/outbound.py`): PDU progress is durable, but
  every worker starts a sender for every destination with its own transaction
  counter, so events can be sent twice; EDUs are in memory; an admin "retry"
  wakes only the worker that handled the request;
- agent job ordering and the concurrency limit (`agents/runtime.py`);
- the backfill "nothing found" retry timer.

Also, `fcs run` accepts `--workers` (hidden from help) but runs a single
uvicorn process: several workers currently mean several processes started by
whatever runs the host application.

**Done looks like:** typing on the bus; one federation sender per server
elected with a database or Redis lock; agent dispatch through a shared queue or
a single elected worker; a tested multi-process deployment in CI.

### Server discovery and keys

**Today:** discovery uses `/.well-known/matrix/server` and then the server name
on port 8448 (`federation/client.py`). There are no SRV lookups and no notary
servers: keys are fetched only from the server itself (`federation/keyring.py`).
Room versions 1 and 2 can be created locally but not joined over federation.

**Done looks like:** `_matrix-fed._tcp` SRV lookups, optional notary key
fetching (`/_matrix/key/v2/query`) for keys of servers that are offline,
old-key handling. Room versions 1 and 2 can probably stay unsupported.

### Federation hardening

**Today:** federation is limited by an allowlist (`federation.mode`), but there
is no per-server rate limiting of inbound requests, no limit on concurrent
inbound transactions per origin, and no mutual TLS option.

**Done looks like:** per-origin request limits and transaction concurrency,
optional mTLS between department servers for networks that require it.

## Priority 3: features

### Push notifications

**Today:** push rules endpoints are stubs (`api/client/misc.py` returns an empty
rule set), `GET /pushers` returns none, and `/sync` always reports zero unread
notifications.

**Done looks like:** the default push rules evaluated on new events,
notification counts in `/sync`, pushers and a push gateway client.

### Thumbnails

**Today:** the thumbnail endpoint returns the original file (`api/media.py`).

**Done looks like:** scaled and cropped thumbnails generated with Pillow (an
optional extra), cached next to the original, with dimension and type limits.

### Presence

**Today:** presence is always `offline`; `PUT .../presence` is accepted and
ignored, and `/sync` returns no presence events.

**Done looks like:** online/unavailable/offline tracked from sync activity on
the bus, sent in `/sync` and as `m.presence` EDUs, with a setting to turn it off.

### GitLab user lifecycle

**Today:** users are created at first login and never updated from GitLab
except at the next login.

**Done looks like:** a periodic sync with the GitLab API that deactivates
blocked or deleted users, updates display names, and optionally maps GitLab
groups to room membership.

### Retention, export and legal hold

**Today:** nothing expires; there is no export.

**Done looks like:** per-server and per-room retention (`m.room.retention`)
with a purge job, admin export of a room's history or a user's data, and a
legal hold flag that suspends purging. Confirm requirements with compliance
first (open question 3 in the plan).

### Lazy-loading members in `/sync`

**Today:** `/messages` already returns only the member events of the senders in
the chunk, but `/sync` ignores the filter's `lazy_load_members` and sends the
full room state on an initial sync. Fine for department-sized rooms, costly for
large ones.

**Done looks like:** `lazy_load_members` honoured in `/sync`.

### Room upgrades

**Today:** `POST /rooms/{roomId}/upgrade` is not implemented.

**Done looks like:** the upgrade endpoint with tombstones, copying state and
power levels, and inviting members.

### Admin API follow-ups

- Purge room history and delete rooms entirely (shutdown currently blocks the
  room and removes local members, but keeps its events).
- Edit a user's display name, avatar and admin flag from the API.
- Reports (`POST /rooms/{roomId}/report/{eventId}`) and a review queue.

## Deferred unless a frontend team needs it

These were ruled out of scope in the plan's decisions log, not forgotten:

- **End-to-end encryption** (keys upload/query/claim, device lists, to-device
  messages, cross-signing, key backup) and E2EE-capable agents. Rooms are
  unencrypted by design.
- **Simplified Sliding Sync** (MSC4186), needed for Element X. The supported
  clients use `/sync` v3 through matrix-js-sdk.
- **Guest access, third-party invites, identity servers, application
  services, spaces hierarchy APIs.**

## Housekeeping

- Keep `docs/PLAN.md` as the historical design record; track new work here.
- When an item is done, remove it from this page and update the module page
  and the README's "Known limitations".
