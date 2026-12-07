# Client-Server API

This document describes the Matrix Client-Server API as implemented in
`src/fast_chat_server`: how it is mounted, how requests are authenticated, the
routes that exist, and the services behind them. Paths below are relative to the
package. For the client developer's view, see `docs/frontend-guide.md`.

## Mounting, CORS and errors

`MatrixServer._mounts()` in `app.py` builds one FastAPI sub-app per area. Each
sub-app is created by `_subapp()`, which sets `app.state.matrix_server`, installs
the Matrix error handlers, adds `ObservabilityMiddleware` and, if origins are
configured, CORS.

| Mount | Routers | CORS origins |
|---|---|---|
| `/.well-known/matrix` | `api/well_known.py` | `["*"]` |
| `{prefix}/_matrix/client` | `api/client/{versions,auth,rooms,spaces,sync,misc}.py`, `api/media.py` `client_router` | `settings.cors.allow_origins` |
| `{prefix}/_matrix/media` | `api/media.py` `legacy_router` | `settings.cors.allow_origins` |
| `{prefix}/_fcs/v1` | `api/fcs.py` plus routers added with `add_fcs_router()` (the agents package adds `/agents`) | `settings.cors.allow_origins` |
| `{prefix}/_fcs/admin/v1` | `api/admin.py` | `settings.cors.allow_origins` |
| `/_matrix/key`, `/_matrix/federation` | key and federation routers; only if `federation.mode != "disabled"` | none |

`{prefix}` is the `client_prefix` passed to `matrix.install(host, client_prefix=...)`
(`_validate_prefix`: empty, or starts with `/` and does not end with `/`). The
standalone `matrix.asgi_app` uses an empty prefix. `install()` puts these mounts
in front of the host app's routes.

CORS uses Starlette's `CORSMiddleware` with methods `GET, POST, PUT, DELETE,
OPTIONS` and headers `Authorization, Content-Type, X-Requested-With, Accept`.
`cors.allow_origins` defaults to `["*"]`; an empty list adds no CORS middleware.

`client_base_url` (used by `/.well-known/matrix/client`, the login response and
`/_fcs/v1/server`) is `settings.public_baseurl` if set, otherwise
`https://{server_name}{prefix}`.

### Errors (`errors.py`)

`MatrixError(status, errcode, error, **extra)` is raised everywhere and rendered
as `{"errcode": ..., "error": ..., **extra}`. `install_error_handlers()` also
maps:

| Exception | Response |
|---|---|
| Starlette 404 / 405 (unknown route or method) | same status, `M_UNRECOGNIZED` |
| Other `HTTPException` | its status, `M_UNKNOWN` |
| `RequestValidationError`, body not JSON | 400 `M_NOT_JSON` |
| `RequestValidationError`, other body problem | 400 `M_BAD_JSON` |
| `RequestValidationError`, missing parameter | 400 `M_MISSING_PARAM` |
| `RequestValidationError`, other | 400 `M_INVALID_PARAM` |
| Any other exception | logged, 500 `M_UNKNOWN` |

`ErrCode` lists the codes in use. Integers read from JSON bodies or headers
(typing `timeout`, `POST /publicRooms` and user directory `limit`, the upload
`Content-Length`) go through `int_param()` in `services/util.py`: a JSON
number or numeric string, otherwise 400 `M_INVALID_PARAM`. Integer query
parameters (`limit`, `timeout`) are validated by FastAPI, with the same
result.

### Dependencies (`api/deps.py`)

- `Server`: the `MatrixServer` from `request.app.state`.
- `Auth`: `require_auth()` reads `Authorization: Bearer <token>`, falling back to
  the deprecated `access_token` query parameter, and calls
  `AuthService.authenticate()`. Missing token: 401 `M_MISSING_TOKEN`. Unknown,
  expired (with `soft_logout: true`) or deactivated: 401 `M_UNKNOWN_TOKEN`.
  The result is a `Requester(user_id, device_id, token_id, is_admin)`.
- `Body`: `json_body()` parses the raw body as a JSON object. Empty body is
  `{}`; invalid JSON is 400 `M_NOT_JSON`; a non-object is 400 `M_BAD_JSON`.
- `require_self(requester, user_id)`: 403 unless the requester is that user or
  a server admin.

## Endpoint reference

All client paths are under `{prefix}/_matrix/client`. "Auth" means an access
token is required.

### Discovery and server info

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/.well-known/matrix/client` | no | `m.homeserver.base_url` = `client_base_url` |
| GET | `/.well-known/matrix/server` | no | `m.server` = `federation.public_host`, or `server_name` with its port (443 if it has none) |
| GET | `/versions` | no | `settings.spec_versions` (default `v1.1` to `v1.12`), empty `unstable_features` |
| GET | `/v3/capabilities` | yes | Room versions (10 and 11 stable, 1 to 9 unstable), password/3PID/login-token changes disabled, display name and avatar changes enabled |
| GET | `{prefix}/_fcs/v1/server` | no | Server name, version, base URL, federation mode, encryption, SSO, `dev_login`, `password_login`, `registration`, `password_min_length`, default room version |
| GET | `{prefix}/_fcs/v1/account` | yes | The caller's `user_id`, `admin`, `has_password` and `identity_providers` (e.g. `["gitlab"]`) |
| GET | `{prefix}/_fcs/v1/agents` | yes | Agent catalogue; only when the agents runtime is used (`agents/api.py`) |
| GET, PUT, DELETE | `{prefix}/_fcs/v1/account/llm` | yes | The caller's own LLM provider for agents; only with the agents runtime. See `docs/agents.md` |
| POST | `{prefix}/_fcs/v1/account/llm/models` | yes | The models a provider offers (also checks the key) |
| GET | `{prefix}/_fcs/v1/account/connections` | yes | The company services the caller may connect, each with their connection (never the token); only with the agents runtime |
| PUT, DELETE | `{prefix}/_fcs/v1/account/connections/{serviceId}` | yes | Connect a service (`token`, and `username` for basic auth; checked against the service first), or remove the connection |

### Login and session (`api/client/auth.py`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/v3/login` | no | Flows: `m.login.password` if `auth.password_login`, `m.login.sso` (GitLab) if SSO is configured, always `m.login.token` |
| GET | `/v3/login/sso/redirect`, `/v3/login/sso/redirect/{idpId}` | no | 302 to GitLab; `redirectUrl` must match `auth.sso_redirect_allowlist`; only idp `gitlab` |
| GET | `{prefix}/_fcs/v1/sso/callback` | no | OIDC callback; checks GitLab groups, provisions the user, 302 to `redirectUrl?loginToken=...` |
| POST | `/v3/login` | no | `m.login.token`, and `m.login.password` (with `identifier` `m.id.user` or the older `user`) when `auth.password_login` is on. Issues access token (and refresh token if `refresh_token: true`); adds `home_server` and `well_known`. Wrong password or unknown user: 403; too many failures for a name: 429 `M_LIMIT_EXCEEDED` |
| POST | `/v3/register` | no | User-interactive auth with one `m.login.dummy` stage. With `auth.password_login` and `auth.registration = "open"`: a user with the `username` and `password` given (`M_USER_IN_USE`, `M_INVALID_USERNAME`, `M_WEAK_PASSWORD`). With `auth.dev_login` (local development) and no `username`: a temporary user with a random name. Then its tokens (none with `inhibit_login`). `kind=guest` is 403 `M_GUEST_ACCESS_FORBIDDEN`; with neither setting, 403 `M_FORBIDDEN` |
| GET | `/v3/register/available` | no | `?username=`: `{"available": true}`, or 400 `M_USER_IN_USE` / `M_INVALID_USERNAME`. Only with open registration |
| POST | `/v3/account/password` | yes | `auth.password_login` only. User-interactive auth with one `m.login.password` stage (the current password); `new_password`; `logout_devices` (default true) signs out the other devices |
| POST | `/v3/refresh` | no | Rotates the refresh token. Reusing a consumed refresh token deletes all tokens of that device (401) |
| POST | `/v3/logout` | yes | Deletes the current device and its tokens |
| POST | `/v3/logout/all` | yes | Deletes all access and refresh tokens and devices of the user |
| GET | `/v3/account/whoami` | yes | `user_id`, `device_id`, `is_guest: false` |

Login tokens and SSO state live in the bus cache (`bus.cache`), so with several
workers they need Redis.

### Sync and filters (`api/client/sync.py`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/v3/sync` | yes | `since`, `timeout`, `filter` (ID or inline JSON), `full_state`; `set_presence` accepted and ignored. Unknown filter ID or bad `since`: 400 `M_INVALID_PARAM`; bad inline JSON: 400 `M_BAD_JSON` |
| POST | `/v3/user/{userId}/filter` | yes | Stores the filter JSON as-is; IDs are `"1"`, `"2"`, ... per user |
| GET | `/v3/user/{userId}/filter/{filterId}` | yes | Returns the stored JSON |

### Rooms: creation and membership (`api/client/rooms.py`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/v3/createRoom` | yes | `RoomService.create_room()`, see below |
| POST | `/v3/join/{roomIdOrAlias}` | yes | `via` and `server_name` query parameters are used as join candidates |
| POST | `/v3/rooms/{roomId}/join` | yes | Same, without server hints |
| POST | `/v3/rooms/{roomId}/invite` | yes | Body `user_id` (400 `M_MISSING_PARAM` without it), optional `reason`; the same for kick, ban and unban |
| POST | `/v3/rooms/{roomId}/leave` | yes | Also rejects invites (remotely if this server is not in the room) |
| POST | `/v3/rooms/{roomId}/kick` | yes | Sends `leave` for the target |
| POST | `/v3/rooms/{roomId}/ban` | yes | Sends `ban` for the target |
| POST | `/v3/rooms/{roomId}/unban` | yes | Sends `leave` for the target |
| POST | `/v3/rooms/{roomId}/forget` | yes | Only after leaving or being banned (400 otherwise; 404 if never in the room). Hides the room from `/sync`'s `leave` section and closes its history (403) until the user joins again |
| GET | `/v3/joined_rooms` | yes | From `current_state_events` |

### Rooms: sending and reading

| Method | Path | Auth | Notes |
|---|---|---|---|
| PUT | `/v3/rooms/{roomId}/send/{eventType}/{txnId}` | yes | Idempotent per `(user, device, txnId)` |
| PUT | `/v3/rooms/{roomId}/redact/{eventId}/{txnId}` | yes | 403 unless the sender may redact the target (own event, or the `redact` power level); `redacts` placed per the room version's `redacts_in_content` |
| PUT | `/v3/rooms/{roomId}/state/{eventType}[/{stateKey}]` | yes | `m.room.member` refused with 403 `M_FORBIDDEN` (use membership endpoints); `m.room.canonical_alias` aliases must resolve to this room (400 `M_BAD_STATE`) |
| GET | `/v3/rooms/{roomId}/state` | yes | Current state; joined, left or banned users |
| GET | `/v3/rooms/{roomId}/state/{eventType}[/{stateKey}]` | yes | Content, or the whole event with `format=event` |
| GET | `/v3/rooms/{roomId}/members` | yes | Current member events; `membership` / `not_membership` filters |
| GET | `/v3/rooms/{roomId}/joined_members` | yes | Joined users only; requester must be joined |
| GET | `/v3/rooms/{roomId}/messages` | yes | `from`, `to`, `dir` (`b`/`f`, else 400 `M_INVALID_PARAM`), `limit` (max 100) |
| GET | `/v3/rooms/{roomId}/event/{eventId}` | yes | One event, subject to the visibility cap; rejected, soft-failed and outlier events are 404 |
| GET | `/v3/rooms/{roomId}/context/{eventId}` | yes | `limit` split before/after; state at the last returned event |

### Ephemeral and read markers

| Method | Path | Auth | Notes |
|---|---|---|---|
| PUT | `/v3/rooms/{roomId}/typing/{userId}` | yes | Must be joined; `timeout` capped at 120 s, 400 `M_INVALID_PARAM` if not an integer |
| POST | `/v3/rooms/{roomId}/receipt/{receiptType}/{eventId}` | yes | `m.read`, `m.read.private` (receipts) or `m.fully_read` (room account data); other types 400 `M_INVALID_PARAM`. Must be joined |
| POST | `/v3/rooms/{roomId}/read_markers` | yes | `m.fully_read`, `m.read`, `m.read.private` |

### Aliases and room directory

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/v3/directory/room/{roomAlias}` | no | Local lookup (`servers` is this server, then the room's other servers), or federation query for remote aliases (`servers` as the remote server returned them) |
| PUT | `/v3/directory/room/{roomAlias}` | yes | Local aliases only; requester must be joined to the room; 409 `M_ROOM_IN_USE` if taken |
| DELETE | `/v3/directory/room/{roomAlias}` | yes | Creator, a server admin, or power level 50 or more |
| GET | `/v3/directory/list/room/{roomId}` | no | `public` / `private` |
| PUT | `/v3/directory/list/room/{roomId}` | yes | Server admins, or joined members with the power level to send `m.room.canonical_alias` (50 by default); else 403 |
| GET | `/v3/publicRooms` | no | Public rooms on this server, sorted by joined members; `limit`; `total_room_count_estimate` counts every match, not just the page |
| POST | `/v3/publicRooms` | yes | Adds `filter.generic_search_term` (substring of the entry's JSON) |

### Spaces

A space is a room created with `creation_content: {"type": "m.space"}`. Its rooms
are `m.space.child` state events (state key: the room ID; content with a non-empty
`via`). Rooms may let the space's members join without an invite with the
`restricted` join rule (`allow: [{"type": "m.room_membership", "room_id": <space>}]`).
These are ordinary state events and join rules; only the hierarchy needs its own
endpoint.

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/v1/rooms/{roomId}/hierarchy` | yes | The space and its rooms, breadth first. `max_depth` (at most 10), `limit` (default 50, at most 100), `from` (the previous `next_batch`), `suggested_only`. Children are ordered by `order`, then when they were added. Each entry is the room's directory summary plus `room_type` and `children_state` (the stripped `m.space.child` events) |

The requester must be able to see the root (403 otherwise; 404 if unknown or
blocked). A child is listed if the requester is joined or invited, or the room is
public, knockable or world readable, or restricted to a room the requester is in;
other children are left out, and so are their own children. Only rooms this
server has state for are listed: the federation hierarchy API is not implemented,
so a child on another server appears only once someone here has joined it. One
walk stops after 500 rooms.

### Profile, account data, users, devices

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/v3/profile/{userId}` | no | Local users only (from the `users` table); 404 otherwise |
| GET | `/v3/profile/{userId}/{field}` | no | `displayname` or `avatar_url`; 404 for other fields or an unset one |
| PUT | `/v3/profile/{userId}/{field}` | yes | `require_self`; other fields or a non-string value 400 `M_INVALID_PARAM`. Also sends a new `m.room.member` to every joined room, in one transaction |
| PUT/GET | `/v3/user/{userId}/account_data/{type}` | yes | Global account data; `require_self`; GET 404 if unset |
| PUT/GET | `/v3/user/{userId}/rooms/{roomId}/account_data/{type}` | yes | Per-room account data; same rules |
| POST | `/v3/user_directory/search` | yes | Substring match on user ID or display name over all active local users; `limit` max 50 |
| GET | `/v3/devices`, `/v3/devices/{deviceId}` | yes | The requester's devices; 404 for an unknown device |
| PUT | `/v3/devices/{deviceId}` | yes | `display_name`; 404 for an unknown device |
| DELETE | `/v3/devices/{deviceId}` | yes | No user-interactive auth; deletes device and tokens |

### Stubs

| Method | Path | Behaviour |
|---|---|---|
| GET | `/v3/pushrules`, `/v3/pushrules/` | Always `{"global": {override, content, room, sender, underride: []}}` |
| GET | `/v3/pushers` | Always `{"pushers": []}` |
| GET | `/v3/presence/{userId}/status` | Always `{"presence": "offline"}` |
| PUT | `/v3/presence/{userId}/status` | Checks `require_self`, stores nothing |

Media routes (`/v1/media/*` here and `{prefix}/_matrix/media/v3/*`) are covered
in `docs/media.md`. The admin API is in `api/admin.py`.

## Not implemented

These routes are not registered, so they return 404 `M_UNRECOGNIZED`:

- Accounts: `/account/deactivate`, `/account/3pid*`, `/login/get_token`.
- End-to-end encryption: `/keys/*`, `/sendToDevice`, `/room_keys/*`.
  (`m.room.encryption` is also refused unless `settings.encryption = "allowed"`.)
- Push rule changes (`/pushrules/global/...`), `/notifications`, pusher set.
- `/rooms/{roomId}/upgrade`, `/knock`, `/search`, `/relations`, `/threads`,
  `/report`, `/initialSync`, `/events`, `/voip/turnServer`, `/thirdparty/*`,
  `/user/{userId}/openid/request_token`.
- Room `invite_3pid` in `createRoom` is rejected with 400 `M_UNRECOGNIZED`.

In `/sync`, `presence`, `to_device` and `device_lists` are always empty,
`rooms.knock` is always `{}` and `unread_notifications` is always zero.

## RoomService (`services/rooms.py`)

### `create_room(creator, body)`

1. Room version: `room_version` or `settings.default_room_version`; must be in
   `CREATABLE_ROOM_VERSIONS` (`"10"`, `"11"`), else 400
   `M_UNSUPPORTED_ROOM_VERSION`.
2. Preset: `preset`, else `public_chat` if `visibility == "public"`, else
   `private_chat`; an unknown preset is 400 `M_INVALID_PARAM`. Invitees must be
   valid user IDs (400 `M_INVALID_PARAM`); `invite_3pid` is refused.
   `initial_state` must be a list of objects with a string `type`, an optional
   string `state_key` and an optional object `content`, else 400 `M_BAD_JSON`.
3. In one transaction: insert the `Room` row (`is_public` from `visibility`),
   then `create_room_event()` for `m.room.create` (`creation_content` merged;
   `creator` only for versions without implicit creator), then via
   `create_event()`: creator's join (with profile), power levels
   (`default_power_levels()` updated with `power_level_content_override`),
   alias and `m.room.canonical_alias` if `room_alias_name`, join rules, history
   visibility, guest access, each `initial_state` item, `m.room.name`,
   `m.room.topic`, and one invite per invitee (`is_direct` copied).

| Preset | `join_rule` | `history_visibility` | `guest_access` | Invitees get PL 100 | `invite` level |
|---|---|---|---|---|---|
| `private_chat` | `invite` | `shared` | `can_join` | no | 0 |
| `trusted_private_chat` | `invite` | `shared` | `can_join` | yes | 0 |
| `public_chat` | `public` | `shared` | `forbidden` | no | 50 |

Default power levels: creator 100, `users_default` 0, `events_default` 0,
`state_default` 50, `ban`/`kick`/`redact` 50; name, avatar, topic and canonical
alias need 50; power levels, history visibility, tombstone, server ACL and
encryption need 100.

### Membership

`change_membership(sender, room_id, target, membership, reason)` backs invite,
leave, kick, ban and unban. Kick and unban are both `leave` with a different
target; the auth rules tell them apart.

- A self-leave with federation enabled first calls `_remote_join_servers()`; if
  this server has no joined local user in the room, the leave is sent through
  another server (`federation.membership.leave_remote()`). This is how remote
  invites are rejected.
- `invite`, `join`, `knock` check `ensure_not_blocked()`.
- `_send_membership()`: for a remote target, federation must be enabled and,
  for invites, `settings.federation.allows(server)`; the invite is co-signed by
  the remote server through the `cosign` hook. Local targets of `invite`/`join`
  must exist in `users` (404 otherwise).

`join(user_id, room_id_or_alias, servers)`:

1. Remote aliases (federation enabled) are resolved with
   `federation.membership.resolve_remote_alias()`, adding the returned servers.
2. For a room ID: `ensure_not_blocked()`, then `_remote_join_servers()`. If no
   local user is joined, candidates are the given servers, the inviter's server
   (if the user has an invite) and the room ID's server, minus this server. If
   there are candidates and federation is enabled, the join is delegated to
   `federation.membership.join_remote()` (make_join/send_join). If the room is
   unknown and there is nobody to ask, 404.
3. Otherwise (local room, or local alias) a transaction resolves the alias,
   checks blocking, returns early if already joined, and sends the join with
   the user's profile.
4. Restricted joins: for `restricted` / `knock_restricted` rooms without a
   pending invite, `_restricted_join_authoriser()` looks for an
   `m.room_membership` allow entry the user is joined to, then picks a joined
   local user with at least the `invite` power level and sets
   `join_authorised_via_users_server`. If none is found, the auth rules reject
   the join.

Blocked rooms are rows in `blocked_rooms`, written by the admin
`shutdown_room` (`services/admin.py`). Local users get 403 when joining or being
invited.

### Aliases and directory

- `resolve_alias()`: local aliases from `room_aliases`; remote ones via
  federation (404 if disabled).
- `resolve_alias_servers()` (used by `GET /directory/room/{roomAlias}`): for a
  remote alias, the servers the remote server returned; for a local one, this
  server first, then the other servers with users in the room, sorted.
- `create_alias()`: alias must be on this server (400 `M_INVALID_PARAM`) and
  free (409).
- `delete_alias()`: creator, admin, or power level 50 or more in the room.
- Public directory: `Room.is_public`, set at creation (`visibility`) or with
  `PUT /directory/list/room/{roomId}` (`set_directory_visibility()`: admins, or
  joined users who may send `m.room.canonical_alias`). Only local rooms are
  listed. Entries include `room_type` (`m.space` for spaces). `GET /publicRooms` has no `since` / `next_batch` paging: `limit`
  only cuts the list.

### Forgetting rooms

`forget(session, room_id, user_id)` needs the user's current membership to be
`leave` or `ban` (400 `M_UNKNOWN` otherwise; 404 if there is no member event
for them). It stores a `forgotten_rooms` row with the membership event ID
(migration `0007_forgotten_rooms`). `/sync` skips a left room whose leave
event is the forgotten one, and `visibility_cap()` gives 403. A new membership
event (for example, joining again) no longer matches the stored ID, so the
room comes back.

### Profiles

`profile()` reads `users.display_name` / `avatar_url`. `set_profile()` updates
the row and sends a new join event (with the profile) in every joined room.

## SyncService (`services/sync.py`)

### Tokens

| Token | Format | Meaning |
|---|---|---|
| Sync token | `s<main>_<typing>` | Everything up to `main` stream position and typing serial `typing` has been seen |
| Page token | `t<pos>` (may be negative) | A point just after stream position `pos`. `dir=b` returns events at or before `pos`; `dir=f` returns events after it |

`parse_page_token()` also accepts sync tokens (it uses the `main` part).
Negative page tokens exist because backfilled history has negative stream
positions (`federation/backfill.py`). Sync tokens are never negative.

The typing serial is per process (`TypingTracker.serial`), so it is only
meaningful on the worker that issued the token.

### `/sync`

`sync()` -> `_sync()`: the timeout is clamped to 0..60 s (`MAX_TIMEOUT_MS`).
The loop reads `notifier.generation`, computes the response, and returns it if
this is an initial sync, `full_state` is set, anything changed, or the deadline
passed. Otherwise it waits on the notifier and recomputes. See
`docs/events-and-state.md` for the notifier.

`_compute()` reads `to_pos = current_stream_position("main")` and the
requester's membership rows from `current_state_events`, then per room:

- **join**: `_joined_room()`. A room is treated as new (full state, no typing
  delta) when there is no `since`, `full_state` is set, or the membership event
  is after `since`.
  - `timeline`: `_timeline()` selects `visible_event()` rows with
    `since < stream_ordering <= to_pos`, newest first, `limit + 1` rows;
    `limited` is true if more than `limit` exist. Returned oldest first. A full
    timeline (initial or newly joined room) that doesn't start with
    `m.room.create` is also `limited`. After a join over federation, the server
    holds only the join, so this tells clients to page back, and `/messages`
    backfills. matrix-js-sdk otherwise discards `prev_batch` for a room it
    already knew from an invite.
  - `prev_batch`: `t<first timeline position - 1>`, or `t<to_pos>` if the
    timeline is empty.
  - `state`: on initial/new rooms, or when `limited`: current state events
    positioned before the timeline start (and after `since` when incremental),
    excluding those in the timeline.
  - `ephemeral`: `m.typing` (if changed since the token's typing serial, or on
    initial sync when someone is typing) and `m.receipt` built from `receipts`
    rows with `since < stream_id <= to_pos`. `m.read.private` receipts are
    only included for their own user.
  - `account_data`: room account data changed in range.
  - `summary` (initial only): heroes (up to 5 other joined/invited users),
    joined and invited counts.
  - An incremental room with nothing new is omitted.
- **invite**: `invite_state` from `_invite_state()`: for remote invites the
  `invite_room_state` the inviting server sent, else stripped
  create/join rules/name/avatar/canonical alias/encryption/topic plus the
  inviter's member event, plus the invite itself. Included when the invite is
  new since `since`.
- **leave/ban**: only on incremental syncs when the membership changed after
  `since`, and not if the room was forgotten at that event; timeline up to the
  leave event, empty state.

Global account data changed in range goes to `account_data`. `next_batch` is
`s<to_pos>_<typing serial>`.

### Filters

Only these fields of a filter are used:

| Field | Effect |
|---|---|
| `room.timeline.limit` | Timeline size, default 10, clamped to 1..100 |
| `room.rooms` | Only these rooms |
| `room.not_rooms` | Exclude these rooms |

Everything else (event type filters, `lazy_load_members`, presence and account
data filters, ...) is stored but ignored.

### History visibility

`visibility_cap()` treats every room as `shared`: joined users see all history;
users who left or were banned see events up to their leave/ban event, until
they forget the room; anyone else gets 403. It is used by `/messages`,
`/context`, `/event`, `/state`, `/state/{eventType}` and `/members`. `/state`
and `/members` return the current state even for users who left.

### `/messages`

`messages()` clamps `limit` to 1..100. `_messages_page()`:

- `dir=b`: from `from` (default: current position) backwards; `to` is an
  exclusive lower bound.
- `dir=f`: from `from` (default: `-(2**62)`, i.e. including backfilled events)
  forwards; `to` is an inclusive upper bound.
- `state`: current member events of the chunk's senders (lazy-loading style).
- `end` is set only if the page is full: `t<last - 1>` backwards, `t<last>`
  forwards.

If a backwards request without `to` runs out of history (no `end`), the
backfiller is asked: `federation.backfill.has_more()` then `backfill()`; if it
stored events, the page is computed again.

### `/context`

`context()` splits `limit` (0..100) as `limit // 2` before and the rest after
the target, all capped by `visibility_cap()`. A target that is rejected,
soft-failed, an outlier or past the cap is 404. `state` is the state after the
last returned event (`StateStore.after()`), falling back to current state if
that is unknown. `start` and `end` are page tokens.

## Ephemeral data (`services/ephemeral.py`)

`TypingTracker` keeps `{room: {user: expiry_ms}}` in memory. `set_typing()`
caps the timeout at `MAX_TYPING_TIMEOUT_MS` (120 s), bumps the serial, wakes
the notifier, and for local users sends an `m.typing` EDU when federation is
enabled. A background reaper expires entries every second. With several
workers, each only sees typing updates it received itself (noted in the module
docstring).

`UserDataService` (also in `services/ephemeral.py`, exposed as
`server.user_data`) stores account data (`account_data`, `room_id = ""` for
global) and receipts (`receipts`, one row per room/type/user/thread). Both
allocate positions on the `main` stream and call `request_wake()`, so they show
up in `/sync` ranges. Only `m.read` receipts from local users are sent to other
servers, as `m.receipt` EDUs.

## Tests

- `tests/integration/test_rooms.py`: room creation and initial sync, invites and
  incremental sync, permissions, pagination, redaction, typing and receipts,
  account data, leaves, custom event types, public rooms and user directory,
  context and filters, capabilities/push rules/presence stubs.
- `tests/integration/test_login.py`: SSO and token login.
- `tests/integration/test_password_login.py`, `tests/integration/test_dev_login.py`:
  password sign-in, registration, password changes, temporary users.
- `tests/integration/test_spaces.py`: spaces and `/hierarchy`.
- `tests/integration/test_app.py`: mounting under a prefix, well-known, error
  format, CORS.
- `tests/integration/test_api_ops_fixes.py`: malformed input gives 400s,
  `m.room.member` via the state endpoint is 403, `publicRooms` totals,
  `/forget`, remote alias servers.
- `tests/integration/test_security.py`: private receipts, literal search
  wildcards, directory publishing needs power, `/event` and `/context`
  visibility and state.
- `tests/e2e/js/e2e.mjs`: the same flows with `matrix-js-sdk`.
