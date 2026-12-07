# Admin API

The admin API lets server admins inspect and manage users, rooms, media and
federation. It is not part of the Matrix spec.

| File | Contents |
|---|---|
| `src/fast_chat_server/api/admin.py` | Routes, `require_admin`, query parameter parsing |
| `src/fast_chat_server/services/admin.py` | `AdminService`: the logic and the audit log |
| `src/fast_chat_server/services/rooms.py` | `RoomService.ensure_not_blocked` |
| `src/fast_chat_server/storage/models.py` | `BlockedRoom`, `AdminAuditEntry` |
| `src/fast_chat_server/storage/migrations/versions/0005_admin_api.py` | Migration that adds both tables |

## Base path

`MatrixServer._mounts` (`app.py`) mounts the router at:

```
{client_prefix}/_fcs/admin/v1
```

With `matrix.install(app, client_prefix="/chat")` that is `/chat/_fcs/admin/v1`.
With `fcs run` (no prefix) it is `/_fcs/admin/v1`. The sub-app uses the same
CORS origins as the client API (`cors.allow_origins`) and the Matrix error
format (`{"errcode": ..., "error": ...}`).

## Who is an admin

A request needs a normal access token (see [`authentication.md`](authentication.md))
whose user has `users.is_admin = true`. `require_admin` returns
`403 M_FORBIDDEN "You are not a server admin"` otherwise; a missing or invalid
token gives `401` as on any other endpoint.

For password users (`auth.password_login`), `is_admin` is set with
`fcs user add --admin`, `fcs user admin` / `no-admin`, or
`POST /users/{user_id}/admin`, and stays until changed.

For GitLab users, `is_admin` is set at every SSO login: true if one of the
user's GitLab groups matches `auth.gitlab.admin_groups` (subgroups included),
false otherwise; a change through the admin API lasts until their next login.
Consequences:

- Adding someone to the admin group in GitLab takes effect at their next login.
- Removing someone takes effect at their next login. Until then their existing
  tokens keep admin rights. To revoke immediately, log them out
  (`POST /users/{user_id}/logout`) or deactivate them.

Admins also get a few extra rights in the client API: `require_self` in
`api/deps.py` lets them act on other users' profile and account data, and
`RoomService.delete_alias` lets them delete any alias.

## Conventions

### Paging

List endpoints take `limit` and `from`:

- `limit`: integer, default 100, clamped to 1..500 (`MAX_PAGE`).
- `from`: integer offset, default 0, must be >= 0 (a negative value gives
  `400 M_INVALID_PARAM`). A non-integer `limit` or `from` also gives `400
  M_INVALID_PARAM`.

The service fetches `limit + 1` rows. If there are more rows than `limit`, the
response contains `next_from` (= `from + limit`). Pass it as `from` for the next
page. No `next_from` means this is the last page.

Paging is offset based. Rows inserted or deleted between requests can shift
pages (items skipped or repeated).

### Booleans in query strings

Filters such as `deactivated` and `quarantined` are parsed by FastAPI: `true`,
`false`, `1`, `0` and similar work.

### IDs in paths

User IDs, room IDs and destinations go into the path as-is
(`/users/@bob:eng.corp.example`). URL-encode them if your client or proxy
requires it.

## Endpoints

### Server

#### `GET /server`

Counts and configuration summary.

```json
{
  "server_name": "eng.corp.example",
  "version": "0.2.0",
  "database": "postgresql",
  "bus": "redis",
  "federation": {"mode": "allowlist", "destinations": 3, "failing_destinations": 1},
  "users": {"total": 42, "active": 40},
  "rooms": 17,
  "events": 9123,
  "media": {
    "count": 12,
    "bytes": 3456789,
    "backend": "local",
    "remote": {"count": 4, "bytes": 812345, "cache_days": 30.0}
  },
  "agents": {
    "registered": 2,
    "credentials": "user",
    "own_providers_available": true,
    "users_with_provider": 9,
    "connections": [{"id": "jira", "name": "Jira", "users": 12}]
  }
}
```

`agents.credentials` is the `agents.credentials` setting (agents can override
it), `own_providers_available` whether `agents.credentials_key` is set, and
`users_with_provider` how many people set up their own LLM provider.
`connections` lists the configured company services (`agents.connections`) and
how many people connected each.

`media.remote` counts the copies of other servers' media kept here, and
`cache_days` is `media.remote_cache_days`.

`bus` is `"redis"` when `redis_url` is set, else `"memory"`.
`failing_destinations` counts destinations with `failures > 0`.

#### `GET /audit?limit=&from=&target=`

The audit log, newest first. `target` filters on the exact target (user ID,
room ID, media ID or destination).

```json
{"entries": [{"ts": 1733390000000, "admin": "@admin:eng.corp.example",
  "action": "deactivate_user", "target": "@bob:eng.corp.example",
  "detail": {"leave_rooms": false}}], "next_from": 100}
```

### Users

#### `GET /users?limit=&from=&search=&deactivated=`

All users on this server (people and agents), ordered by user ID. `search` is a
case-insensitive substring match on user ID or display name (`%` and `_` match
themselves, here and in room search). `deactivated`
filters by status. Response: `{"users": [User, ...], "next_from"?: int}` where
`User` is:

```json
{"user_id": "@bob:eng.corp.example", "display_name": "Bob Brown", "avatar_url": null,
 "user_type": null, "admin": false, "deactivated": false, "created_ts": 1733390000000}
```

`user_type` is `null` for people, `"agent"` for LLM agents and `"dev"` for
temporary users (`auth.dev_login`).

#### `POST /users`

Creates a password user; needs `auth.password_login` (else `400 M_FORBIDDEN`),
whatever `auth.registration` says. Body: `username` (required; `alice` or
`@alice:server_name`, lowercased), `password` (required; at least
`auth.password_min_length`), `display_name` (default: the user name), `admin`
(default `false`). Errors: `400 M_USER_IN_USE`, `M_INVALID_USERNAME`,
`M_WEAK_PASSWORD`. Writes `create_user` with `{"admin_user": ...}`. Response: the
new `User`.

#### `GET /users/{user_id}`

A `User` plus:

- `has_password`: whether the user can sign in with a password
- `devices`: `[{device_id, display_name, last_seen_ts, last_seen_ip}]`
- `external_ids`: `[{provider, subject}]` (for example `{"provider": "gitlab", "subject": "1002"}`)
- `rooms`: `{room_id: membership}` for memberships `join`, `invite` and `knock`
- `llm_provider`: the LLM provider they set up for agents, or `null`:
  `{provider, model, base_url, has_api_key, updated_ts, usable}`. Never the key,
  nor its last characters
- `connections`: their connections to company services, by service id:
  `[{service, name, username, account_name, status, usable, created_ts,
  updated_ts}]`. Never the token, nor its last characters

Only local users are found. An unparseable ID gives `400 M_INVALID_PARAM`; a
remote or unknown user gives `404 M_NOT_FOUND`. The same applies to the other
`/users/{user_id}/...` endpoints.

#### `POST /users/{user_id}/deactivate`

Body (optional): `{"leave_rooms": true}` (default `true`; must be a boolean, else
`400 M_INVALID_PARAM`). Steps:

1. Refuses to deactivate the calling admin (`400 M_INVALID_PARAM`).
2. In one transaction: sets `users.is_deactivated = true`, removes the LLM
   provider (and API key) and the connections (and tokens) they set up, and
   writes an audit entry
   `deactivate_user` with `{"leave_rooms": ...}`.
3. `AuthService.logout_all`: deletes all access tokens, refresh tokens and
   devices of the user.
4. If `leave_rooms`: for each room where the user is joined, invited or
   knocking, sends a `leave` membership on the user's behalf with reason
   `"Account deactivated"`. Failures are logged and skipped.

Response: `{"user_id": ..., "deactivated": true, "left_rooms": [room_id, ...]}`.

After this, every request with an old token fails (`401`), refresh fails, and a
new GitLab login fails with `403 M_USER_DEACTIVATED`, even if GitLab still
admits the user. Profile, messages and media are kept.

#### `POST /users/{user_id}/reactivate`

Sets `is_deactivated = false` and writes `reactivate_user`. Response:
`{"user_id": ..., "deactivated": false}`. The user has to log in again; rooms
left during deactivation are not rejoined.

#### `POST /users/{user_id}/password`

Sets a user's password (any local user, including GitLab users, who can then
sign in either way). Body: `password` (required), `logout_devices` (default
`true`: signs them out everywhere). Writes `set_password` with
`{"logout_devices": ...}`. Response: `{"user_id": ...}`.

#### `POST /users/{user_id}/admin`

Body: `{"admin": true}` or `{"admin": false}`. Grants or removes server admin
rights; admins can't remove their own (`400 M_FORBIDDEN`). Writes `set_admin` with
`{"admin_user": ...}`. Response: `{"user_id": ..., "admin": ...}`.

#### `DELETE /users/{user_id}/llm`

Removes the LLM provider a user set up for agents, with its API key (for
example after the key leaked). Agents that run on people's own providers stop
answering them until they set one up again. Writes `remove_llm_provider` with
`{"provider": ...}`. `404 M_NOT_FOUND` if they have none. Response:
`{"user_id": ..., "removed": true}`.

#### `DELETE /users/{user_id}/connections/{service_id}`

Removes a user's connection to a company service, with its token (for example
after the token leaked, or when they leave a team). Agents that need it ask them
to connect again. Writes `remove_connection` with `{"service": ...}`. `404
M_NOT_FOUND` if they haven't connected it. Response: `{"user_id": ...,
"service": ..., "removed": true}`.

#### `POST /users/{user_id}/logout`

Counts the user's access tokens, writes `logout_user` with `{"tokens": n}`, then
calls `logout_all` (tokens, refresh tokens and devices are deleted). Response:
`{"user_id": ..., "revoked_tokens": n}`. The user can sign in again.

### Rooms

#### `GET /rooms?limit=&from=&search=`

Rooms known to this server, newest first (`created_ts` descending, then room
ID). `search` is a case-insensitive substring match on the room ID, the
current `m.room.name` `name` or the current `m.room.canonical_alias` `alias`
(only those values, not the rest of the event JSON). Response:
`{"rooms": [RoomSummary, ...], "next_from"?: int}`:

```json
{"room_id": "!abc:eng.corp.example", "name": "Team", "canonical_alias": "#team:eng.corp.example",
 "creator": "@alice:eng.corp.example", "room_version": "11", "created_ts": 1733390000000,
 "public": true, "joined_members": 3, "joined_local_members": 2, "blocked": false}
```

`public` is the room directory flag (`rooms.is_public`).

#### `GET /rooms/{room_id}`

A `RoomSummary` plus:

- `members`: `{user_id: membership}` for every membership in current state
  (including `leave` and `ban`)
- `local_aliases`: aliases in this server's alias table, sorted
- `block`: `null`, or `{"by": admin_user_id, "reason": ..., "ts": ...}`
- `state`: the full current state, sorted by `(type, state_key)`

Unknown room: `404 M_NOT_FOUND`.

#### `POST /rooms/{room_id}/shutdown`

Body (optional): `{"reason": "..."}` (must be a string). Default reason:
`"This room has been shut down by an administrator"`. Steps, in
`AdminService.shutdown_room`:

1. In one transaction:
   - `404` if the room is unknown.
   - Sets `rooms.is_public = false` (removes it from the public directory).
   - Deletes every row in `room_aliases` for the room and remembers them.
   - Inserts a `blocked_rooms` row (if not already blocked) with the admin, reason
     and time. An existing block is kept as is.
   - Collects members with membership `join`, `invite` or `knock` that belong
     to this server.
   - Writes `shutdown_room` with `{"reason", "removed_aliases"}`.
2. After commit, for each local member sends a `leave` on their behalf with the
   reason. Failures are logged and skipped.

Response: `{"room_id": ..., "removed_members": [...], "removed_aliases": [...]}`.

Remote users are not affected; the room continues on other servers. Events are
not deleted or redacted. The `m.room.canonical_alias` state event is not
changed, so it may still name a deleted alias.

#### `POST /rooms/{room_id}/unblock`

Deletes the `blocked_rooms` row and writes `unblock_room`. `404` if the room is
not blocked. Response: `{"room_id": ..., "blocked": false}`. Aliases, directory
listing and memberships are not restored.

### Blocked rooms: where the block is enforced

`RoomService.ensure_not_blocked` raises
`403 M_FORBIDDEN "This room has been blocked by a server administrator"`. It is
called from:

| Location | Effect |
|---|---|
| `RoomService.join` (`services/rooms.py`) | Local users can't join, by room ID or alias, locally or via a remote server |
| `RoomService.change_membership` for `invite`, `join`, `knock` | No invites into or knocks on the room |
| `MembershipHandler.on_invite` (`federation/membership.py`) | Invites from other servers to local users are refused |
| `MembershipHandler.make_membership` for `make_join` | Remote users can't join through this server (`make_leave` is allowed) |
| `MembershipHandler.send_membership` for `send_join` | The same, for a server that skips `make_join` and builds the event itself |

Leaving is always allowed. Sending messages is not checked, but after a
shutdown there are no local members left to send.

### Media

#### `GET /media?limit=&from=&user_id=&quarantined=`

Local media, newest first. `user_id` filters by uploader (exact match);
`quarantined` by status. Response: `{"media": [Media, ...], "next_from"?: int}`:

```json
{"media_id": "AbC...", "mxc": "mxc://eng.corp.example/AbC...", "content_type": "text/plain",
 "upload_name": "notes.txt", "size": 14, "sha256": "...", "user_id": "@alice:eng.corp.example",
 "created_ts": 1733390000000, "quarantined": false}
```

#### `POST /media/{media_id}/quarantine` and `/unquarantine`

Sets `media.quarantined` and writes `quarantine_media` / `unquarantine_media` with
`{"uploader": ...}`. Returns the updated `Media` object. While quarantined,
`MediaService.get` treats the media as missing, so downloads and thumbnails
return `404`. The file stays on disk. Unknown media: `404`.

#### `DELETE /media/{media_id}`

Deletes the `media` row and writes `delete_media` with `{"uploader", "size"}` in
one transaction, then deletes the file from the media store. Response:
`{"media_id": ..., "deleted": true}`. Events that reference the `mxc://` URI are
not changed.

### Other servers' media (copies kept here)

When local users open media from another server, this server fetches it once
and keeps a copy ([`media.md`](media.md#media-across-servers)). These endpoints
manage the copies. `{origin}` is the other server's name, `{media_id}` the ID
from its `mxc://` URI. Using this server's own name is `400`.

#### `GET /media/remote?limit=&from=&origin=&quarantined=`

Copies, most recently viewed first. `origin` filters by server (exact match).
Response: `{"media": [RemoteMedia, ...], "next_from"?: int}`:

```json
{"origin": "sales.corp.example", "media_id": "XyZ...", "mxc": "mxc://sales.corp.example/XyZ...",
 "content_type": "image/png", "upload_name": "chart.png", "size": 3512, "sha256": "...",
 "fetched_ts": 1767000000000, "last_access_ts": 1767100000000, "quarantined": false}
```

#### `POST /media/remote/{origin}/{media_id}/quarantine` and `/unquarantine`

Quarantined copies return `404` to local users, are never fetched again and never
expire. Quarantining media nobody has fetched yet adds a placeholder row
(`fetched_ts` 0, size 0), so it is blocked before anyone opens it;
unquarantining a placeholder removes it. Audit: `quarantine_media` /
`unquarantine_media` with the `mxc://` URI as target. Returns the `RemoteMedia`.

#### `DELETE /media/remote/{origin}/{media_id}`

Removes the copy (row and file). It is fetched again the next time a local user
opens it; quarantine it to block it instead. Audit: `delete_media` with
`{"size"}`. Response: `{"mxc": ..., "deleted": true}`. Unknown copy: `404`.

#### `POST /media/remote/purge`

Body `{"older_than_days": number}` (optional; default `media.remote_cache_days`).
Removes every copy not viewed for that long; quarantined copies are kept. Runs
in batches of 500 before responding. Audit: `purge_remote_media` with target
`remote_media` and `{"older_than_days", "removed", "bytes"}`. Response:
`{"older_than_days": 30.0, "removed": 12, "bytes": 3456789}`. A negative or
non-numeric value is `400`.

The same expiry also runs on its own every hour (see `media.remote_cache_days`
in [`configuration.md`](configuration.md)).

### Federation

#### `GET /federation/destinations`

```json
{"mode": "allowlist", "destinations": [{"destination": "sales.corp.example",
  "last_stream": 812, "stream_lag": 3, "failures": 0, "retry_after_ts": null,
  "backing_off": false}]}
```

- `last_stream`: the local stream position the destination has acknowledged.
- `stream_lag`: current main stream position minus `last_stream`. It is an upper
  bound on unsent events, because not every stream position is an event in a
  room the destination shares.
- `retry_after_ts`: when the next retry is due, or `null`.
- `backing_off`: `retry_after_ts` is in the future, or this process's outbound
  sender is backing off.

This endpoint is not paged.

#### `POST /federation/destinations/{destination}/retry`

Resets `failures` and `retry_after_ts` to 0, writes `retry_destination`, and
calls `OutboundSender.retry_now(destination, force=True)` so this process sends
immediately. `404` if the destination has never been contacted. Response:
`{"destination": ..., "retrying": true}`.

## Audit log

`AdminService._audit` adds an `AdminAuditEntry` in the same transaction as the
change it records, and also logs it at INFO on the
`fast_chat_server.services.admin` logger. Read-only endpoints are not audited.

| Action | Target | `detail` |
|---|---|---|
| `deactivate_user` | user ID | `{"leave_rooms": bool}` |
| `reactivate_user` | user ID | `{}` |
| `create_user` | user ID | `{"admin_user": bool}` |
| `set_password` | user ID | `{"logout_devices": bool}` |
| `set_admin` | user ID | `{"admin_user": bool}` |
| `logout_user` | user ID | `{"tokens": int}` |
| `remove_llm_provider` | user ID | `{"provider": str}` |
| `remove_connection` | user ID | `{"service": str}` |
| `shutdown_room` | room ID | `{"reason": str, "removed_aliases": [...]}` |
| `unblock_room` | room ID | `{}` |
| `quarantine_media`, `unquarantine_media` | media ID | `{"uploader": user_id}` |
| `delete_media` | media ID | `{"uploader": user_id, "size": int}` |
| `quarantine_media`, `unquarantine_media`, `delete_media` (copies) | `mxc://origin/media_id` | `{}`, or `{"size": int}` for delete |
| `purge_remote_media` | `remote_media` | `{"older_than_days", "removed", "bytes"}` |
| `retry_destination` | server name | `{}` |

The audit entry for deactivation and shutdown is written before the follow-up
leaves; the members actually removed are only in the HTTP response.

## Tables (migration 0005)

`0005_admin_api.py` (revision `0005`, down revision `0004`) creates:

**`admin_audit`** (`AdminAuditEntry`)

| Column | Type | Notes |
|---|---|---|
| `id` | BIGINT (INTEGER on SQLite) | primary key, autoincrement |
| `ts` | BIGINT | milliseconds since epoch, indexed |
| `admin` | VARCHAR(255) | admin user ID |
| `action` | VARCHAR(64) | see table above |
| `target` | VARCHAR(255) | indexed |
| `detail` | TEXT | JSON object |

**`blocked_rooms`** (`BlockedRoom`)

| Column | Type | Notes |
|---|---|---|
| `room_id` | VARCHAR(255) | primary key |
| `blocked_by` | VARCHAR(255) | admin user ID |
| `reason` | TEXT | nullable |
| `blocked_ts` | BIGINT | milliseconds since epoch |

The migration runs automatically at startup when `auto_migrate` is true, or with
`fcs migrate`.

## Examples

```sh
BASE=https://eng.corp.example/chat/_fcs/admin/v1
AUTH="Authorization: Bearer $ADMIN_TOKEN"

curl -H "$AUTH" "$BASE/server"
curl -H "$AUTH" "$BASE/users?search=brown&limit=50"
curl -H "$AUTH" "$BASE/users?deactivated=true"
curl -H "$AUTH" "$BASE/users/@bob:eng.corp.example"
curl -H "$AUTH" -X POST "$BASE/users/@bob:eng.corp.example/deactivate" \
     -H 'Content-Type: application/json' -d '{"leave_rooms": false}'
curl -H "$AUTH" -X POST "$BASE/users/@bob:eng.corp.example/reactivate"
curl -H "$AUTH" -X POST "$BASE/users/@bob:eng.corp.example/logout"

curl -H "$AUTH" "$BASE/rooms?search=rumour"
curl -H "$AUTH" "$BASE/rooms/!abc:eng.corp.example"
curl -H "$AUTH" -X POST "$BASE/rooms/!abc:eng.corp.example/shutdown" \
     -H 'Content-Type: application/json' -d '{"reason": "policy"}'
curl -H "$AUTH" -X POST "$BASE/rooms/!abc:eng.corp.example/unblock"

curl -H "$AUTH" "$BASE/media?quarantined=true"
curl -H "$AUTH" -X POST "$BASE/media/AbCdEf/quarantine"
curl -H "$AUTH" -X DELETE "$BASE/media/AbCdEf"

curl -H "$AUTH" "$BASE/federation/destinations"
curl -H "$AUTH" -X POST "$BASE/federation/destinations/sales.corp.example/retry"

curl -H "$AUTH" "$BASE/audit?target=@bob:eng.corp.example"
```

In the Docker Compose stack there is no prefix: use
`http://localhost:8008/_fcs/admin/v1` and log in as the mock user `admin`.

## Limitations

- For GitLab users, admin status follows `auth.gitlab.admin_groups` and is
  refreshed only at login; a change made with `POST /users/{user_id}/admin`
  lasts until their next login.
- No endpoints to edit profiles, delete rooms or events, purge history, or
  redact.
- Shutdown only affects local users; the room keeps running on other servers.
- Unblocking does not undo the rest of a shutdown.
- Quarantine hides media from download but keeps the file; deleting removes the
  file but leaves references in events.
- Paging is offset based and not stable under concurrent changes.
- `retry` wakes the outbound sender of the process that handled the request
  only. Senders in other worker processes finish their current backoff wait
  before they re-read the destination row.

## Tests

`tests/integration/test_admin.py`:

| Test | Covers |
|---|---|
| `test_only_admins` | 403 for a normal user, 401 without token, `/server` counts |
| `test_users` | paging with `next_from`, search, details, self-deactivation refused, deactivation (rooms left, tokens dead, SSO login refused), `deactivated` filter, reactivation, admin logout with `revoked_tokens` |
| `test_room_shutdown` | search, summary fields, details, shutdown removes members and aliases, unlists, blocks joins; unblock allows joins again |
| `test_media_admin` | list by uploader, quarantine hides downloads, `quarantined` filter, unquarantine, delete removes the file |
| `test_audit_log` | entries newest first, `detail`, `target` filter |
| `test_federation_destinations` | destination status, backoff after a partition, `failing_destinations`, manual retry delivers queued events |
| `test_retry_after_restart` | retry works after a restart when the backoff exists only in the database |

Copies of other servers' media: `tests/integration/test_federated_media.py`
(`test_remote_media_admin`: listing, `/server` counts, quarantine before
fetching, delete and fetch again, purge, validation, audit;
`test_unused_copies_expire`, `test_viewing_a_copy_keeps_it`).

People's LLM providers: `tests/integration/test_agent_providers.py`
(`test_admin_and_deactivation`: `/server` counts, user details without the
key, removal, audit, removal on deactivation).

People's connections to company services:
`tests/integration/test_agent_connections.py` (`test_admins_and_deactivation`).

Password users: `tests/integration/test_password_login.py`
(`test_admin_created_users_sign_in`, `test_admin_resets_passwords_and_admin_rights`).
