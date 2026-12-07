# Authentication

This document describes how users sign in, how accounts are created, and how
access tokens, refresh tokens and devices work. The code lives in:

| File | Contents |
|---|---|
| `src/fast_chat_server/services/sso.py` | GitLab OpenID Connect flow (`SsoService`), `group_matches` |
| `src/fast_chat_server/services/auth.py` | Accounts, devices, access/refresh/login tokens (`AuthService`, `Requester`) |
| `src/fast_chat_server/api/client/auth.py` | `/login`, `/refresh`, `/logout`, `/account/whoami` |
| `src/fast_chat_server/api/fcs.py` | The SSO callback route `/_fcs/v1/sso/callback` |
| `src/fast_chat_server/api/deps.py` | Token extraction and the `Auth` dependency |
| `src/fast_chat_server/testing/mock_oidc.py` | A fake GitLab OIDC provider for tests and local development |

Users sign in with GitLab SSO (then `m.login.token`), with a user name and
password when `auth.password_login` is on (see "Passwords" below), or, in local
development, as temporary users (`auth.dev_login`). Any combination can be on.

## Overview of the login flow

```
client                         homeserver                              GitLab
  | GET {prefix}/_matrix/client/v3/login/sso/redirect?redirectUrl=U         |
  |------------------------------>| check U against allowlist               |
  |                               | store state, nonce, PKCE verifier       |
  |<--- 302 to authorization_endpoint (code + PKCE S256) -------------------|
  |------------------------------------------------------------------------>|
  |<--- 302 to {prefix}/_fcs/v1/sso/callback?code=..&state=.. --------------|
  |------------------------------>| exchange code at token_endpoint ------->|
  |                               | verify ID token, check groups           |
  |                               | provision user, create login token      |
  |<--- 302 to U?loginToken=T ----|                                         |
  | POST /v3/login {type: m.login.token, token: T}                          |
  |------------------------------>| consume T, issue access token           |
```

The SSO part is standard OpenID Connect and works with any provider that
publishes `/.well-known/openid-configuration`. The GitLab-specific parts are the
claim names: `nickname` and `groups_direct` in the ID token, and `groups` in the
userinfo response.

## SSO with GitLab (`services/sso.py`)

### Enabling SSO

`SsoService.enabled` is true when both `auth.gitlab.issuer` and
`auth.gitlab.client_id` are set. When it is false, `GET /v3/login` does not
advertise `m.login.sso`, and starting the flow returns
`400 M_UNRECOGNIZED "SSO is not configured"`.

The client secret is read from `auth.gitlab.client_secret` if set, otherwise from
the file `auth.gitlab.client_secret_file` (whitespace stripped). If neither is
set an empty string is sent. The file is read on every token exchange, so it can
be rotated without a restart.

Register the GitLab application with scopes `openid profile email` and the
redirect URI returned by `SsoService.callback_url`:

```
{client_base_url}/_fcs/v1/sso/callback
```

`client_base_url` is `public_baseurl` if it is set, otherwise
`https://{server_name}{client_prefix}`. Set `public_baseurl` when the server is
reached over another host, port or scheme (for example `http://localhost:8008`
in the Docker Compose stack).

### Step 1: redirect (`SsoService.start`)

`GET /v3/login/sso/redirect?redirectUrl=...` (and
`/v3/login/sso/redirect/{idp_id}`, where `idp_id` must be `gitlab`, otherwise
`404 M_NOT_FOUND`; without `redirectUrl`, `400 M_MISSING_PARAM`):

1. Checks `redirectUrl` against `auth.sso_redirect_allowlist` (see below).
2. Generates a random `state`, `nonce` and PKCE `code_verifier`, and computes the
   S256 `code_challenge`.
3. Stores `{redirect_url, nonce, verifier}` in the bus cache under
   `sso_state:{state}` with a TTL of 10 minutes (`STATE_TTL_MS`).
4. Fetches the provider metadata (cached in memory for one hour,
   `METADATA_TTL_S`) and returns a `302` to `authorization_endpoint` with
   `response_type=code`, `scope=openid profile email`, `state`, `nonce` and the
   PKCE parameters.

### Step 2: callback (`SsoService.finish`)

`GET {prefix}/_fcs/v1/sso/callback?code=...&state=...`. Both parameters are
required: if GitLab redirects back without `code` (for example
`?error=access_denied` when the user cancels), the result is
`400 M_MISSING_PARAM`.

1. Looks up `sso_state:{state}` in the bus cache. If it is missing or expired:
   `400 M_FORBIDDEN "Unknown or expired SSO session"`. The entry is deleted, so a
   state can only be used once.
2. Exchanges the code at `token_endpoint` (`grant_type=authorization_code`,
   `client_id`, `client_secret`, `redirect_uri`, `code_verifier`). Any non-200
   response gives `403 M_FORBIDDEN`; a 200 response that isn't JSON or has no
   `id_token` gives `502 M_UNKNOWN`.
3. Verifies the ID token: signature against the provider JWKS (RS256 or ES256;
   on failure the JWKS is refetched once to handle key rotation), and the
   claims `iss` (from metadata, falling back to the configured issuer), `aud`
   (= `client_id`), `exp`, `nonce` (must match the stored nonce) and `sub`.
   Failures give `403 M_FORBIDDEN "Invalid ID token: ..."`.
4. Collects the user's groups (see next section) and applies `allowed_groups`.
5. Computes `is_admin` from `admin_groups`.
6. Provisions the user (`AuthService.provision_user`) and creates a login token.
7. Returns a `302` to `redirectUrl?loginToken=...` (existing query parameters of
   the redirect URL are kept).

Errors in the callback are returned as Matrix JSON errors to the browser; the
user is not redirected back to the client in that case.

### Groups: `groups_direct` and inherited groups

By default the groups come only from the ID token claim `groups_direct`. In
GitLab this lists groups the user is a *direct* member of. A user who is a
member of `eng` only (and inherits access to `eng/platform`) has
`groups_direct = ["eng"]`.

With `auth.gitlab.include_inherited_groups = true`, and if the metadata has a
`userinfo_endpoint`, the server also calls the userinfo endpoint with the OAuth
access token and appends its `groups` claim. If that request does not return 200
it is ignored silently, and only `groups_direct` is used.

### `allowed_groups`, `admin_groups` and `group_matches`

```python
def group_matches(group: str, configured: list[str]) -> bool:
    return any(group == c or group.startswith(c.rstrip("/") + "/") for c in configured)
```

A configured group matches itself and all its subgroups: `eng` matches a user
group `eng` or `eng/platform`, but not `engineering`. It does not work the other
way: configuring `eng/platform` does not admit a user whose only group is `eng`.

- `allowed_groups`: if non-empty, at least one of the user's groups must match,
  otherwise `403 M_FORBIDDEN "You are not in a GitLab group with access to this
  server"`. If empty, anyone who can sign in to GitLab gets an account.
- `admin_groups`: if any of the user's groups matches, the user is a server
  admin (see [`admin.md`](admin.md)). An empty list means no admins.

### Redirect allowlist

`SsoService.check_redirect_url` accepts `redirectUrl` only if it matches an entry
of `auth.sso_redirect_allowlist` (`core/redirects.py`). Otherwise the result is
`400 M_FORBIDDEN`. The default allowlist is empty, so SSO is unusable until you
configure it.

Each entry is an absolute `http`/`https` URL. The scheme, host and port must match
exactly; the host is compared case-insensitively. Shell-style wildcards (`*`,
`?`, `[...]`, via `fnmatch.fnmatchcase`) apply only to the part after the host.
For example, `https://chat.eng.corp.example/*` allows any page on that origin.
An entry with a wildcard in its scheme or host, such as `https://chat.eng.corp.example*`,
fails settings validation at startup. A `redirectUrl` with credentials
(`user@host`), a backslash, whitespace or control characters is always refused.

### Login tokens

`AuthService.create_login_token` makes a random token `fcsl_<random>` and stores
`login_token:{sha256(token)} -> user_id` in the bus cache for 2 minutes
(`LOGIN_TOKEN_TTL_MS`). `consume_login_token` reads and deletes the entry, so a
token works once. A missing or expired token gives `403 M_FORBIDDEN`.

SSO state and login tokens live in the bus cache. With several worker processes
the bus must be Redis or Dragonfly, otherwise the callback or the login can land
on a process that does not have the entry (see [`bus.md`](bus.md)).

## Accounts (`AuthService.provision_user`)

Users are keyed by their external identity, not by username. The table
`user_external_ids` maps `(provider, subject)` (here `("gitlab", sub)`, GitLab's
immutable user ID) to a Matrix user ID.

- **Known identity:** if the user is deactivated, the callback fails with
  `403 M_USER_DEACTIVATED`. Otherwise `is_admin` is overwritten with the value
  computed at this login, and the existing user ID is returned. Display name and
  user ID are not updated.
- **New identity:** the localpart is derived from the `nickname` claim, falling
  back to `preferred_username`, then `sub`. `normalize_localpart`
  (`core/ids.py`) lowercases it and replaces every character outside
  `[a-z0-9._=\-/+]` with `_`. If `@localpart:server_name` is taken, `-2`, `-3`,
  ... is appended until it is free. The display name is the `name` claim, or the
  localpart. A renamed GitLab user keeps the old Matrix ID.

`ensure_local_user` creates local users without an external identity (used for
agents). It does not change existing users.

## Passwords (`auth.password_login`)

Off by default. When on, `GET /v3/login` lists `m.login.password` first, and
`/_fcs/v1/server` reports `password_login`, `registration` and
`password_min_length`, which the web client uses to show its sign-in and sign-up
forms. Code: `services/passwords.py` (hashing, names, creating users),
`AuthService.check_password` / `register_password_user` / `change_password`,
and the endpoints in `api/client/auth.py`.

**Storage.** Hashes are in `user_passwords` (one row per user; migration
`0008`), not in `users`. A user without a row (GitLab users, agents, temporary
users) can't sign in with a password; an admin can give them one. Hashes use
scrypt from the Python standard library (n=2^14, r=8, p=1, 16-byte salt), stored
as `scrypt$n$r$p$salt$hash`, so the cost can be raised later. Hashing runs in a
thread, off the event loop.

**User names.** `alice`, `Alice` and `@alice:server_name` all mean
`@alice:server_name`: names are lowercased, and must then be a valid strict
localpart (`a-z 0-9 . _ = - / +`), else `400 M_INVALID_USERNAME`. A user ID on
another server is refused.

**Signing in** (`POST /v3/login`, `type: m.login.password`): the user comes from
`identifier: {"type": "m.id.user", "user": ...}` or the older top-level `user`;
other identifier types are `400`. A wrong password and an unknown user both get
`403 M_FORBIDDEN "Invalid user name or password"`, and take the same time (an
unknown user is checked against a dummy hash). A deactivated user with the right
password gets `403 M_USER_DEACTIVATED`. Tokens are issued as for SSO logins
(`refresh_token`, `device_id`, `initial_device_display_name`).

**Lockout.** Each failure for a user name counts in the bus cache
(`login_failures:<user_id>`, shared by all workers with Redis). After
`auth.login_attempts_per_window` (10) failures within
`auth.login_attempt_window_seconds` (15 min), every attempt for that name gets
`429 M_LIMIT_EXCEEDED` with `retry_after_ms` until the window ends; a successful
sign-in resets the count. It's per user name, not per client address: it stops
guessing one account's password, and also lets someone lock an account out for
the window. There is no limit per address yet.

**Creating accounts.** `auth.registration` decides who can:

- `admin` (default): only admins, with `fcs user add` (see
  [configuration.md](configuration.md#fcs-user-)) or the admin API
  (`POST /_fcs/admin/v1/users`, and "Create user" in the web client's admin
  console). `POST /v3/register` returns `403 M_FORBIDDEN`.
- `open`: anyone who can reach the server, with `POST /v3/register` (`username`,
  `password`, user-interactive auth with one `m.login.dummy` stage, as for
  temporary users). A taken name is `400 M_USER_IN_USE`, a short password
  `400 M_WEAK_PASSWORD`. `GET /v3/register/available?username=` checks a name
  first. New users are never admins.

The first admin comes from `fcs user add NAME --admin`. Admin rights of password
users are kept in `users.is_admin` and changed with `fcs user admin` /
`no-admin` or `POST /_fcs/admin/v1/users/{id}/admin`. (For GitLab users, every
sign-in recomputes it from `auth.gitlab.admin_groups`.)

**Changing a password** (`POST /v3/account/password`): user-interactive auth with
one `m.login.password` stage, the current password (`auth: {"type":
"m.login.password", "password": ...}`; an `identifier`, if given, must be the
caller), and `new_password`. Without `auth`: `401` with the flow. With
`password_login` off: `403 M_FORBIDDEN`. A wrong current password counts as
a failed attempt. `logout_devices` (default `true`) signs out every other device;
the one making the request stays signed in. Admins set passwords with
`POST /_fcs/admin/v1/users/{id}/password`, which by default signs the user out
everywhere.

`GET /_fcs/v1/account` tells a signed-in client whether its user has a password
(`has_password`) and which identity providers it's linked to; the web client
shows "Change password" only when there is one.

## Temporary users for development (`auth.dev_login`)

For running the server and client on one machine without GitLab. Off by default;
when on, the server logs a warning at startup and `/_fcs/v1/server` reports
`"dev_login": true`, which makes the web client show "Continue as a temporary
user".

`POST /_matrix/client/v3/register` (`api/client/auth.py`) uses the spec's
user-interactive auth with a single `m.login.dummy` stage:

1. Without `auth`, or with another stage: `401` with `session`, `flows:
   [{"stages": ["m.login.dummy"]}]` and `params: {}`.
2. With `auth: {"type": "m.login.dummy"}`: `AuthService.create_dev_user` makes a
   user `@dev-<adjective>-<animal>-<4 digits>:server_name` (display name like
   "Curious Otter", `user_type` `dev`, not an admin) and issues tokens as
   `/login` does (`refresh_token`, `device_id`, `initial_device_display_name`).
   `inhibit_login: true` returns only `user_id` and `home_server`.

A requested `username` and `password` are ignored. There is no password and no
external identity, so after signing out (or losing the browser's storage) the
user can't sign in again; each registration is a new user. `kind=guest` is
refused (`403 M_GUEST_ACCESS_FORBIDDEN`). With `dev_login` off (and
`auth.registration` not `open`), `/register` returns `403 M_FORBIDDEN`.

When `auth.registration` is also `open`, a `/register` request with a `username`
creates a password user, and one without creates a temporary user.

Never turn it on for a server other people can reach: anyone could create
accounts and use them, with no rate limit.

## Access tokens, refresh tokens and devices

### Storage

Tokens are random strings with a prefix: `fcs_` (access), `fcsr_` (refresh),
`fcsl_` (login). Only the SHA-256 hex digest (`hash_token`) is stored, in
`access_tokens.token_hash` and `refresh_tokens.token_hash`.

### Login (`POST /v3/login`)

`type: m.login.token` is accepted, and `m.login.password` when
`auth.password_login` is on (see "Passwords" above); anything else gives
`400 M_UNKNOWN`.
A missing `token` is `400 M_MISSING_PARAM`, and an
`initial_device_display_name` that is not a string is `400 M_INVALID_PARAM`.
`AuthService.issue_tokens`:

- Uses `device_id` from the body, or generates a random 10-character upper-case
  ID. A `device_id` must be a string of 1 to 255 characters; otherwise the
  request gets `400 M_INVALID_PARAM` before the login token is used up. A new
  device row is created if needed. Logging in to an existing device first
  deletes that device's access and refresh tokens, so the earlier session ends.
  `initial_device_display_name` sets or updates the device's display name.
- If the body has `"refresh_token": true`, creates a refresh token and an access
  token that expires after `auth.access_token_lifetime_seconds` (default 3600).
- Without it, the access token expires after
  `auth.non_refreshable_token_lifetime_seconds` (default 7 days). The client then
  signs in again, which also checks the user's GitLab groups again. Set it to
  `null` for tokens that never expire.

The response has `user_id`, `device_id`, `access_token`, `home_server`,
`well_known.m.homeserver.base_url`, `expires_in_ms` when the token expires, and
`refresh_token` when requested.

### Authenticating requests

`api/deps.py` takes the token from `Authorization: Bearer ...` or, deprecated,
the `access_token` query parameter. `AuthService.authenticate` then:

| Condition | Result |
|---|---|
| No token | `401 M_MISSING_TOKEN` |
| Unknown hash | `401 M_UNKNOWN_TOKEN` |
| `expires_ts` in the past | `401 M_UNKNOWN_TOKEN`, with `soft_logout: true` if the token came with a refresh token (otherwise `false`: sign in again) |
| User deactivated | `401 M_UNKNOWN_TOKEN "Account has been deactivated"` |

On success it returns a `Requester(user_id, device_id, token_id, is_admin)`.
`is_admin` is read from the `users` row on every request.

### Refresh (`POST /v3/refresh`)

A missing `refresh_token` is `400 M_MISSING_PARAM`. `AuthService.refresh`
implements rotation with reuse detection:

1. Look up the refresh token. Unknown: `401 M_UNKNOWN_TOKEN`.
2. If it has already been exchanged (`next_token_id` is set), assume theft:
   delete every access and refresh token of that user's device and return
   `401 M_UNKNOWN_TOKEN "Refresh token already used"`. The device row itself
   stays.
3. If the user is deactivated: `401 M_UNKNOWN_TOKEN`.
4. Otherwise issue a new access/refresh pair for the same device, set the old
   token's `next_token_id`, and delete the access tokens that were issued with
   the old refresh token. `next_token_id` is set with a conditional update
   (`WHERE next_token_id IS NULL`). If a concurrent refresh of the same token
   got there first, this one rolls back and is treated as reuse (step 2).

The response contains `access_token`, `refresh_token` and `expires_in_ms`
(`auth.access_token_lifetime_seconds`). Refresh tokens themselves do not
expire; they end when used, on logout, or on reuse.

### Logout and devices

| Endpoint | Effect |
|---|---|
| `POST /v3/logout` | `delete_device`: deletes the current device and all its access and refresh tokens |
| `POST /v3/logout/all` | `logout_all`: deletes all of the user's access tokens, refresh tokens and devices |
| `DELETE /v3/devices/{device_id}` | `delete_device`; no user-interactive auth (the access token is the proof) |
| `GET /v3/account/whoami` | `{user_id, device_id, is_guest: false}` |

Admins can also log users out and deactivate them; see [`admin.md`](admin.md).

## What is checked when

| Check | When |
|---|---|
| Redirect URL allowlist | Start of SSO |
| ID token signature and claims | SSO callback |
| `allowed_groups` | SSO callback only |
| `admin_groups` (sets `users.is_admin`) | SSO callback only |
| Deactivated flag | SSO callback, every authenticated request, refresh |
| Access token expiry | Every authenticated request (all tokens, unless `non_refreshable_token_lifetime_seconds` is `null`) |

Consequences:

- Group membership is evaluated only at login. Removing someone from the
  allowed group in GitLab does not end their sessions until their next sign-in:
  at the latest when a refresh token or a non-refreshable access token
  (`auth.non_refreshable_token_lifetime_seconds`) runs out, if the client then
  has to sign in again. Use the admin API (logout or deactivate) to cut access
  immediately.
- Admin status follows the same rule: it is granted or removed at the next SSO
  login, and stays in force for existing tokens until then.
- A deactivated user can still complete GitLab sign-in, but provisioning fails,
  so no login token is created.

## Mock GitLab (`testing/mock_oidc.py`)

`create_mock_oidc_app(issuer, users=..., client_id="fcs", client_secret="secret",
browser_url=None)` returns a FastAPI app that behaves like GitLab's OIDC
endpoints:

| Path | Behaviour |
|---|---|
| `/.well-known/openid-configuration` | Discovery. `authorization_endpoint` uses `browser_url`; the others use `issuer` |
| `/oauth/discovery/keys` | JWKS with one generated RSA key (`kid: mock-1`) |
| `/oauth/authorize` | Signs in the user named in `login_hint`; without it, shows an HTML page listing users |
| `/oauth/token` | Checks client credentials, code, `redirect_uri` and PKCE; returns an RS256 ID token with `nickname`, `preferred_username`, `name`, `email`, `groups_direct` |
| `/oauth/userinfo` | Returns `sub`, `nickname`, `name`, `groups` (the same list as `groups_direct`) |

There are no passwords. Codes and access tokens are kept in memory. The default
users are:

| Username | Name | Groups | `sub` |
|---|---|---|---|
| `alice` | Alice Anders | `eng`, `eng/platform` | 1001 |
| `bob` | Bob Brown | `eng` | 1002 |
| `carol` | Carol Chen | `sales` | 1003 |
| `admin` | Chat Admin | `eng`, `eng/chat-admins` | 1004 |

`fcs mock-oidc` runs it (see [`configuration.md`](configuration.md)). In
`docker-compose.yml` the `mock-gitlab` service runs with
`--issuer http://mock-gitlab:9000 --browser-url http://localhost:9000`: the
homeserver reaches it over the Compose network, while browsers are sent to
`localhost:9000`. The homeserver is configured with `allowed_groups=["eng"]` and
`admin_groups=["eng/chat-admins"]`, so `alice` and `bob` can log in, `admin` is a
server admin, and `carol` is rejected.

The mock does not check `redirect_uri` against a registered value, and the
userinfo endpoint does not model GitLab's inherited memberships. It is for
development only.

## Settings

All under `auth` (`AuthSettings`) and `auth.gitlab` (`GitLabSettings`) in
`settings.py`. Environment variables use `FCS_AUTH__...` and
`FCS_AUTH__GITLAB__...`.

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `auth.provider` | `"gitlab"` | `"gitlab"` | Only value supported |
| `auth.sso_redirect_allowlist` | `list[str]` | `[]` | Allowed `redirectUrl` values; wildcards only after the host (e.g. `https://ui.example/*`) |
| `auth.access_token_lifetime_seconds` | `int` | `3600` | Lifetime of access tokens issued with a refresh token |
| `auth.non_refreshable_token_lifetime_seconds` | `int \| None` | `604800` (7 days) | Lifetime of access tokens issued without a refresh token; `null`: never expire |
| `auth.dev_login` | `bool` | `False` | **Local development only.** Anyone who can reach the server can sign in as a new temporary user with a random name, without credentials (`POST /v3/register` with `m.login.dummy`); the client shows "Continue as a temporary user". Works without GitLab configured. A warning is logged at startup |
| `auth.password_login` | `bool` | `False` | Sign in with a user name and password (`m.login.password`). Works with or without GitLab. Accounts come from `fcs user add`, the admin API / console, or sign-up (below). See [authentication.md](authentication.md#passwords-authpassword_login) |
| `auth.registration` | `"admin" \| "open"` | `"admin"` | With `password_login`: `admin` = only admins create accounts; `open` = anyone who can reach the server can sign up from the login page (`POST /v3/register`) |
| `auth.password_min_length` | `int` | `8` | Minimum length of new passwords (1 to 1024) |
| `auth.login_attempts_per_window` | `int` | `10` | Failed password attempts for one user name before it's locked (`429 M_LIMIT_EXCEEDED`) until the window ends |
| `auth.login_attempt_window_seconds` | `int` | `900` | The window for those failed attempts |
| `auth.gitlab.issuer` | `str \| None` | `None` | OIDC issuer URL, e.g. `https://gitlab.corp.example` |
| `auth.gitlab.client_id` | `str \| None` | `None` | OAuth application ID |
| `auth.gitlab.client_secret` | `SecretStr \| None` | `None` | OAuth secret (takes precedence over the file) |
| `auth.gitlab.client_secret_file` | `Path \| None` | `None` | File holding the secret |
| `auth.gitlab.allowed_groups` | `list[str]` | `[]` | Groups (and subgroups) allowed to log in; empty = everyone |
| `auth.gitlab.admin_groups` | `list[str]` | `[]` | Groups (and subgroups) whose members are server admins |
| `auth.gitlab.include_inherited_groups` | `bool` | `False` | Also read `groups` from the userinfo endpoint |

## Tests

- `tests/integration/test_login.py`: advertised flows, user creation and stable
  user ID across logins, `allowed_groups` rejection (`carol`), admin group,
  redirect allowlist, single-use login tokens, bad callback state, missing and
  unknown tokens, unsupported login types, refresh rotation and reuse
  detection, logout, `/_fcs/v1/server`.
- `tests/integration/test_security.py`: concurrent redemption of one login
  token, expiry of tokens without refresh (and `null` lifetime), concurrent
  refreshes counted as reuse, login to an existing device revoking its old
  tokens.
- `tests/integration/test_password_login.py`: password sign-in, lockout, open
  registration, changing passwords, admin password resets and admin rights,
  `fcs user` commands.
- `tests/integration/test_dev_login.py`: temporary users, `inhibit_login`,
  guests refused, `dev_login` without GitLab.
- `tests/integration/test_admin.py::test_users`: deactivation blocks tokens and
  later SSO logins; reactivation; admin logout.
- `tests/unit/core/test_core_misc.py::test_normalize_localpart`.
- The tests use `TestHomeserver` (`testing/harness.py`), which runs the mock
  provider in-process with `allowed_groups=["eng"]`,
  `admin_groups=["eng/chat-admins"]` and redirect allowlist `https://ui.test/*`.
  `TestHomeserver.login(username, refresh=...)` drives the full browser flow.

`include_inherited_groups` has no test.
