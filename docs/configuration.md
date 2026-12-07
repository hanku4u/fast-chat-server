# Configuration

This document covers every setting in `src/fast_chat_server/settings.py`, the
`fcs` command line (`src/fast_chat_server/cli.py`), and the `Dockerfile` and
`docker-compose.yml` at the repository root.

## How settings are loaded

`Settings` is a `pydantic_settings.BaseSettings` with:

```python
SettingsConfigDict(env_prefix="FCS_", env_nested_delimiter="__", extra="ignore", frozen=True)
```

- **In code:** `Settings(server_name="eng.corp.example", auth={"gitlab": {...}})`.
  Nested groups can be passed as dicts or as the model classes
  (`GitLabSettings(...)`).
- **From the environment:** every field is read from `FCS_<FIELD>`. Nested
  fields use `__`: `FCS_FEDERATION__MODE=open`, `FCS_AUTH__GITLAB__CLIENT_ID=fcs`.
  Names are case-insensitive (the pydantic-settings default).
- **Lists and dicts** in environment variables are JSON:
  `FCS_AUTH__GITLAB__ALLOWED_GROUPS='["eng"]'`,
  `FCS_FEDERATION__SERVERS='{"sales.corp.example": "https://matrix.sales.corp.example:8448"}'`.
- Arguments passed in code take precedence over environment variables. Both are
  read, even when you construct `Settings(...)` in code.
- Unknown `FCS_*` variables are ignored (`extra="ignore"`). There is no `.env`
  file support.
- Settings are immutable after creation (`frozen=True`).

`server_name` has no default, so `Settings()` without `FCS_SERVER_NAME` fails.
The `fcs run` and `fcs migrate` commands build `Settings()` from the
environment only.

## Top-level settings

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `server_name` | `str` | required | The Matrix server name (`eng.corp.example`, optionally with `:port`). Part of every user and room ID; do not change it after users exist |
| `public_baseurl` | `str \| None` | `None` | Base URL clients use, including the mount prefix, e.g. `https://eng.corp.example/chat`. A trailing `/` is stripped. When unset, `https://{server_name}{client_prefix}` is used. Used for the SSO callback URL and the `well_known` in login responses |
| `database_url` | `str` | `sqlite+aiosqlite:///./fcs.db` | SQLAlchemy async URL. Only `sqlite` and `postgresql` backends are accepted (`postgresql+asyncpg://...` needs the `postgres` extra) |
| `database_echo` | `bool` | `False` | Log every SQL statement (SQLAlchemy `echo`) |
| `auto_migrate` | `bool` | `True` | Run Alembic migrations to head at startup. On Postgres a transaction-level advisory lock keeps concurrent workers from migrating at the same time |
| `redis_url` | `str \| None` | `None` | Redis or Dragonfly URL for the shared bus. Unset: in-memory bus (single process). See [`bus.md`](bus.md) |
| `signing_key` | `SecretStr \| None` | `None` | The federation signing key as a line `ed25519 <version> <base64 seed>` |
| `signing_key_path` | `Path \| None` | `None` | File holding the signing key; created if missing |
| `key_validity_period_ms` | `int` | `86400000` (24 h) | `valid_until_ts` offset in this server's published keys (`/_matrix/key/v2/server`) |
| `old_verify_keys` | `dict[str, {key, expired_ts}]` | `{}` | Retired signing keys by key ID, published so other servers can verify events signed with them. See [Rotating the signing key](#rotating-the-signing-key) |
| `default_room_version` | `str` | `"11"` | Room version for new rooms. Must be in `CREATABLE_ROOM_VERSIONS` (`"10"`, `"11"`) |
| `encryption` | `"disabled" \| "allowed"` | `"disabled"` | With `disabled`, sending an `m.room.encryption` event is refused (`403`) |
| `spec_versions` | `list[str]` | `v1.1` ... `v1.12` | Versions advertised on `/_matrix/client/versions` |
| `web_client` | `bool` | `True` | The standalone server (`fcs run`, `MatrixServer.asgi_app`) serves the bundled web client at `/`, with `/config.json` telling it where the API is. Only in packages built with the client (the PyPI releases); not used with `install()` |
| `web_client_brand` | `str \| None` | `None` | The name the web client shows on its login page and title; default `server_name` |
| `enable_docs` | `bool` | `False` | Serve OpenAPI docs: `/docs` and `/openapi.json` under each mounted sub-app (for example `{prefix}/_matrix/client/docs`). Use **Authorize** in Swagger UI with an access token to try endpoints that need sign-in |

### Validators

- `server_name` must parse with `core.ids.parse_server_name`; otherwise
  `ValueError` (e.g. `"bad name"` fails).
- `public_baseurl` has its trailing slash removed.
- `default_room_version` must be in `CREATABLE_ROOM_VERSIONS`.
- `federation.allowlist` entries must each be valid server names.
- `old_verify_keys`: each `key` must be a valid ed25519 public key for its key
  ID.
- `auth.sso_redirect_allowlist`: each pattern is checked by
  `core.redirects.check_redirect_pattern` (see below).
- `media.backend = "s3"` needs `media.s3.bucket`; `media.s3.prefix` must not
  start with `/`.
- `agents.credentials = "user"`, or any `agents.connections`, needs
  `agents.credentials_key` or `agents.credentials_key_file`.
- `agents.allowed_base_urls` and each connection's `base_url` must be `http(s)`
  URLs (a trailing `/` is stripped); connection ids must be unique.

The property `Settings.federation_public_host` returns `federation.public_host`
if set, else `{host}:{port or 443}` from `server_name`.

## `federation` (`FederationSettings`)

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `mode` | `"allowlist" \| "open" \| "disabled"` | `"allowlist"` | `allowlist`: only servers in `allowlist`. `open`: any server. `disabled`: no federation, and `/_matrix/key` and `/_matrix/federation` are not mounted |
| `allowlist` | `list[str]` | `[]` | Server names allowed in `allowlist` mode |
| `public_host` | `str \| None` | `None` | Value of `m.server` in `/.well-known/matrix/server`. Default `<server_name host>:443` |
| `servers` | `dict[str, str]` | `{}` | Static routes: server name to base URL. Skips discovery for those servers |
| `retry_initial_seconds` | `float` | `5.0` | First retry delay after a failed send to a server |
| `retry_max_seconds` | `float` | `3600.0` | Maximum retry delay. The delay is `min(initial * 2**(failures-1), max)` |

`FederationSettings.allows(server_name)` implements the mode check and is used
for inbound requests, outbound sends, backfill and invites.

## `cors` (`CorsSettings`)

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `allow_origins` | `list[str]` | `["*"]` | CORS origins for the client API, legacy media paths, `/_fcs/v1` and the admin API. `/.well-known/matrix` always allows `*`; key and federation paths have no CORS |

Allowed methods are `GET, POST, PUT, DELETE, OPTIONS`; allowed headers are
`Authorization, Content-Type, X-Requested-With, Accept` (`app.py`).

## `auth` (`AuthSettings`) and `auth.gitlab` (`GitLabSettings`)

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `auth.provider` | `"gitlab"` | `"gitlab"` | Only value |
| `auth.sso_redirect_allowlist` | `list[str]` | `[]` | Allowed SSO `redirectUrl` values. Each is an absolute `http`/`https` URL; `fnmatch` wildcards only after the host (e.g. `https://ui.example/*`) |
| `auth.access_token_lifetime_seconds` | `int` | `3600` | Lifetime of access tokens issued together with a refresh token |
| `auth.non_refreshable_token_lifetime_seconds` | `int \| None` | `604800` (7 days) | Lifetime of access tokens issued without a refresh token; `null`: they never expire |
| `auth.dev_login` | `bool` | `False` | **Local development only.** Anyone who can reach the server can sign in as a new temporary user with a random name, without credentials (`POST /v3/register` with `m.login.dummy`); the client shows "Continue as a temporary user". Works without GitLab configured. A warning is logged at startup |
| `auth.password_login` | `bool` | `False` | Sign in with a user name and password (`m.login.password`). Works with or without GitLab. Accounts come from `fcs user add`, the admin API / console, or sign-up (below). See [authentication.md](authentication.md#passwords-authpassword_login) |
| `auth.registration` | `"admin" \| "open"` | `"admin"` | With `password_login`: `admin` = only admins create accounts; `open` = anyone who can reach the server can sign up from the login page (`POST /v3/register`) |
| `auth.password_min_length` | `int` | `8` | Minimum length of new passwords (1 to 1024) |
| `auth.login_attempts_per_window` | `int` | `10` | Failed password attempts for one user name before it's locked (`429 M_LIMIT_EXCEEDED`) until the window ends |
| `auth.login_attempt_window_seconds` | `int` | `900` | The window for those failed attempts |
| `auth.gitlab.issuer` | `str \| None` | `None` | OIDC issuer URL |
| `auth.gitlab.client_id` | `str \| None` | `None` | OAuth application ID. SSO is enabled when `issuer` and `client_id` are set |
| `auth.gitlab.client_secret` | `SecretStr \| None` | `None` | OAuth secret |
| `auth.gitlab.client_secret_file` | `Path \| None` | `None` | File with the secret, used if `client_secret` is unset |
| `auth.gitlab.allowed_groups` | `list[str]` | `[]` | Groups (with subgroups) allowed to log in. Empty: everyone |
| `auth.gitlab.admin_groups` | `list[str]` | `[]` | Groups (with subgroups) whose members are admins |
| `auth.gitlab.include_inherited_groups` | `bool` | `False` | Also read groups from the userinfo endpoint |

Each `sso_redirect_allowlist` entry must be an absolute `http` or `https` URL
with a host and no user info, whitespace, control characters or backslashes.
A wildcard (`*`, `?`, `[`, `]`) in the scheme or host is refused at startup
(`ValueError`). A `redirectUrl` matches when its scheme, host (case-insensitive)
and port equal the pattern's and the rest of the URL matches the rest of the
pattern.

Details: [`authentication.md`](authentication.md).

## `media` (`MediaSettings`)

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `backend` | `"local" \| "s3"` | `"local"` | Where files are stored. `local`: under `store_path`. `s3`: in `media.s3.bucket` (needs the `s3` extra) |
| `store_path` | `Path` | `media_store` (relative to the working directory) | Where uploaded files are stored, as `<store_path>/<first 2 chars>/<media_id>` |
| `max_upload_bytes` | `int` | `52428800` (50 MiB) | Larger uploads get `413 M_TOO_LARGE`; also returned as `m.upload.size` from the media config endpoint |
| `max_bytes_per_user` | `int \| None` | `None` | Total bytes of local media one user may store; an upload past it gets `413 M_TOO_LARGE`. `None` means no quota |
| `allow_unauthenticated_download` | `bool` | `False` | Serve the deprecated unauthenticated `/_matrix/media/v3/download` paths |
| `remote_fetch` | `bool` | `True` | Fetch other servers' media over federation when local users ask for it, and keep a copy. Only servers that `federation` allows are asked |
| `remote_max_bytes` | `int \| None` | `None` | Largest remote file to fetch (`None`: `max_upload_bytes`); larger ones get `502 M_TOO_LARGE` |
| `remote_timeout_seconds` | `float` | `60` | Limit for one remote fetch, start to finish |
| `remote_retry_seconds` | `float` | `30` | After a failed fetch, return the same error for this long before asking the origin again |
| `remote_cache_days` | `float` | `30` | Copies of other servers' media that nobody has viewed for this many days are removed (fetched again if needed). Checked hourly, by one worker at a time. `0` keeps them forever. Quarantined copies are never removed |

### `media.s3` (`S3Settings`)

Used when `media.backend` is `s3`. Environment variables are
`FCS_MEDIA__S3__<NAME>`, e.g. `FCS_MEDIA__S3__BUCKET`.

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `bucket` | `str \| None` | `None` | The bucket. Required with `backend = "s3"` (startup fails without it) |
| `prefix` | `str` | `""` | Prepended to every object key, e.g. `fcs/` to share a bucket. Must not start with `/` |
| `region` | `str \| None` | `None` | AWS region. For S3-compatible stores, whatever they expect (often `us-east-1`) |
| `endpoint_url` | `str \| None` | `None` | The S3 API URL of an S3-compatible store, e.g. `https://rgw.example.com` for Ceph RGW. `None`: AWS |
| `force_path_style` | `bool` | `False` | Path-style URLs (`endpoint/bucket/key`). Ceph RGW and MinIO usually need it |
| `access_key_id` | `str \| None` | `None` | Credentials. Leave both unset to use the standard AWS chain (`AWS_ACCESS_KEY_ID`, shared config files, IAM roles) |
| `secret_access_key` | `SecretStr \| None` | `None` | |
| `connect_timeout_seconds` | `float` | `10` | Connection timeout to the store |
| `read_timeout_seconds` | `float` | `60` | Read timeout |
| `redirect_downloads` | `bool` | `False` | Answer client downloads with a `307` to a presigned URL instead of sending the file. Needs bucket CORS for the web client, and the response lacks the server's security headers. Federation downloads are always sent by the server |
| `redirect_expiry_seconds` | `int` | `300` | How long a presigned URL works |

## `metrics` (`MetricsSettings`)

Needs the `metrics` extra (`prometheus-client`).

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | `bool` | `False` | Serve Prometheus metrics |
| `path` | `str` | `/_fcs/metrics` | Path on the host app's root (not under the client prefix) |
| `bearer_token` | `SecretStr \| None` | `None` | If set, scrapers must send `Authorization: Bearer <token>`; otherwise `401` |

Only `GET` and `HEAD` are accepted. If the `PROMETHEUS_MULTIPROC_DIR`
environment variable is set, metrics are collected with prometheus-client's
multiprocess collector.

## `tracing` (`TracingSettings`)

Needs the `tracing` extra (OpenTelemetry).

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | `bool` | `False` | Create spans |
| `exporter` | `"global" \| "otlp" \| "console"` | `"global"` | `global`: use the tracer provider set up by the host app or `opentelemetry-instrument`. `otlp` / `console`: the server sets up its own provider; OTLP reads the standard `OTEL_EXPORTER_OTLP_*` variables |
| `service_name` | `str` | `fast-chat-server` | `service.name` resource attribute (own provider only) |
| `sample_ratio` | `float` (0..1) | `1.0` | Parent-based trace ID ratio sampler (own provider only) |
| `agent_content` | `bool` | `False` | Include prompts and model replies on agent spans |

## `agents` (`AgentSettings`)

Whose LLM provider agents run on, and the company services people connect for
agent tools. See `docs/agents.md`, "People's own providers" and "Connections to
company services".

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `credentials` | `"server" \| "user"` | `"server"` | `server`: each agent runs on the model it was registered with, on the operator's key. `user`: agents run on the provider each person sets up in their settings, and don't answer people who haven't. An agent can override this with `MatrixAgent(credentials=...)` |
| `credentials_key` | `SecretStr \| None` | `None` | Encrypts the API keys and connection tokens people save: 32 random bytes, base64 (`openssl rand -base64 32`). Needed when any agent uses `user`; the server refuses to start without it. Changing it makes saved keys unreadable, so people have to enter them again |
| `credentials_key_file` | `Path \| None` | `None` | A file holding the same, instead of `credentials_key` |
| `openai` | `bool` | `True` | Offer OpenAI itself (`https://api.openai.com/v1`) |
| `allowed_base_urls` | `list[str]` | `[]` | OpenAI-compatible servers people may choose (Ollama, vLLM, LiteLLM...), e.g. `["http://ollama.internal:11434/v1"]`. Exact base URLs; they may be on private networks |
| `allow_public_base_urls` | `bool` | `False` | Also accept any other `https` base URL a person enters, if its host resolves to public addresses only (checked on every request) |
| `test_timeout_seconds` | `float` | `15` | Timeout for listing a provider's models, or checking a connection's token, from the settings page |
| `connections` | `list[ConnectionServiceSettings]` | `[]` | Company services people connect their own accounts to, for agent tools (below). Needs `credentials_key` |
| `connection_timeout_seconds` | `float` | `30` | Timeout for agent tools' requests to connected services |

Each entry of `connections`:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | `str` | required | What agents and tools call it (`MatrixAgent(connections=["jira"])`, `ctx.deps.connection("jira")`): lower-case letters, digits, `-` and `_`, up to 32 |
| `kind` | `"gitlab" \| "jira" \| "confluence" \| "custom"` | `"custom"` | A preset for `name`, `auth` and `check_path` |
| `name` | `str \| None` | the kind's name, or `id` | Shown to people ("Connect Jira") |
| `base_url` | `str` | required | Where the service is, e.g. `https://jira.corp.example`. Tools' requests go to paths under it. May be on a private network |
| `auth` | `"bearer" \| "header" \| "basic" \| None` | from `kind`, else `bearer` | How the token is sent: `Authorization: Bearer`, a header of its own, or basic auth with a user name people enter too |
| `header` | `str \| None` | `None` | The header for `auth: "header"`, e.g. `X-JFrog-Art-Api` |
| `check_path` | `str \| None` | from `kind` | A path that answers 200 for a valid token, ideally with the account's details. `None`: tokens are saved unchecked |
| `token_url` | `str \| None` | `None` | Where people create a token, linked next to the form |
| `ca_bundle` | `Path \| None` | `None` | A PEM file of CA certificates, for services with certificates from an internal CA |

As environment variables: `FCS_AGENTS__CREDENTIALS=user`,
`FCS_AGENTS__CREDENTIALS_KEY=...`,
`FCS_AGENTS__ALLOWED_BASE_URLS='["http://ollama.internal:11434/v1"]'`,
`FCS_AGENTS__CONNECTIONS='[{"id": "jira", "kind": "jira", "base_url": "https://jira.corp.example"}]'`.

## Signing key

The signing key signs this server's events and federation requests. Keep it
stable. To replace it, follow [Rotating the signing key](#rotating-the-signing-key):
a key that simply changes leaves other servers unable to verify the events
signed with the previous one.

`_load_signing_key` in `app.py` runs when `MatrixServer` is constructed:

1. If `signing_key` is set, parse it with `SigningKey.from_line`. The line must
   have exactly three whitespace-separated parts, the first being `ed25519`, and
   a 32-byte unpadded-base64 seed. Otherwise `ValueError`.
2. Else if `signing_key_path` is set, call `load_or_create_signing_key`: read the
   file if it exists; otherwise generate a key with a random version `a_XXXX`,
   create parent directories, and write the file with mode `0600` (opened with
   `O_EXCL`, so an existing file is never overwritten).
3. Else generate an ephemeral key and log a warning. Use this for development
   only.

The format is the same as Synapse's signing key file, so keys can be moved
between implementations. Generate one with `fcs gen-key`.

With several workers sharing a `signing_key_path`, create the file before
starting them (for example with `fcs gen-key -o`), so they don't race to
create it.

### Rotating the signing key

1. Generate the new key: `fcs gen-key -o /secrets/signing.key.new`. Its version
   must differ from the old key's (generated versions are random).
2. Print the old key's entry: `fcs retire-key /secrets/signing.key`. It prints
   `{"ed25519:<version>": {"key": "<public key>", "expired_ts": <now in ms>}}`.
3. Add that entry to `FCS_OLD_VERIFY_KEYS` (a JSON object; keep earlier entries),
   point `signing_key_path` at the new key, and restart every worker.

`/_matrix/key/v2/server` then lists the new key in `verify_keys` and the old one
in `old_verify_keys`. Other servers accept the old key for events with an
`origin_server_ts` before its `expired_ts`. Keep the entry for as long as other
servers may need to verify old events (backfill, `/event`); there is no reason
to remove it.

## Command line (`fcs`)

`fcs` is the console script `fast_chat_server.cli:main`. All server
configuration comes from `FCS_*` environment variables.

### `fcs gen-key [-o PATH]`

Generates an ed25519 signing key.

- Without `-o`: prints the key line to stdout.
- With `-o PATH` / `--output PATH`: writes a new key to `PATH` with mode `0600`
  and prints `wrote ed25519:<version> to PATH`. Refuses (exit code 1) if the file
  exists.

### `fcs retire-key KEY_FILE [--expired-ts MS]`

Prints the `old_verify_keys` entry for a signing key file that is being
replaced, as JSON: its key ID, public key and `expired_ts` (default: now). See
[Rotating the signing key](#rotating-the-signing-key).

### `fcs migrate`

Builds `Settings()` from the environment (so `FCS_SERVER_NAME` is required),
applies all migrations to `FCS_DATABASE_URL` and prints `database is up to date`.
Useful with `auto_migrate=false`.

### `fcs run [--host HOST] [--port PORT]`

Runs a standalone server with uvicorn (needs the `server` extra).

| Option | Default |
|---|---|
| `--host` | `127.0.0.1` |
| `--port` | `8008` |

It serves `MatrixServer.asgi_app`, which mounts every path at the root with no
client prefix (the client API is at `/_matrix/client`), and the bundled web
client at `/` when the package has it (`web_client`). uvicorn runs with
`proxy_headers=True` and `timeout_graceful_shutdown=5`, so requests still running
at shutdown can hold it up for 5 seconds at most. (Long-polling `/sync` requests
don't: they end as soon as the process gets SIGINT or SIGTERM, see
[architecture.md](architecture.md#serving-install-vs-asgi_app).)

`fcs run` always runs one process; there is no `--workers` option. To run
several workers, run several `fcs run` processes (or your own uvicorn/gunicorn
setup) against Postgres and Redis.

### `fcs user ...`

Manage password users (`auth.password_login`) directly in the database, without
a running server. It reads the same `FCS_*` variables (`FCS_SERVER_NAME`,
`FCS_DATABASE_URL`) and applies migrations first unless `auto_migrate` is off.
Use it to create the first admin.

| Command | What it does |
|---|---|
| `fcs user add NAME [--admin] [--display-name TEXT] [--password-stdin]` | Creates `@name:server_name` with a password. Fails if the name is taken |
| `fcs user passwd NAME [--keep-sessions] [--password-stdin]` | Sets a new password and signs the user out everywhere (unless `--keep-sessions`) |
| `fcs user admin NAME` / `fcs user no-admin NAME` | Grants or removes server admin rights |

The password is asked for twice on the terminal, or read from the first line of
stdin with `--password-stdin` (for scripts: `echo "$PW" | fcs user add ...`). It
is never a command-line argument, which would show in the shell history and the
process list. It has to meet `auth.password_min_length`.

### `fcs media ...`

Maintains the media store, without a running server. It reads the same `FCS_*`
variables as the server.

| Command | What it does |
|---|---|
| `fcs media copy-from-local [--source DIR] [--overwrite]` | Copies every file from a local media directory (default `FCS_MEDIA__STORE_PATH`) into the configured store, keeping the same keys. Files the store already has are skipped unless `--overwrite`. The local files are left in place. Refuses to run while `media.backend` is `local` |
| `fcs media purge-remote [--older-than-days N]` | Removes copies of other servers' media not viewed for N days (default `media.remote_cache_days`), as the hourly sweep does. Quarantined copies are kept |
| `fcs media check [--limit N]` | Compares the `media` and `remote_media` rows with the files in the store and lists rows with no file (their downloads are 404) and files with no row. Exits 1 if any row has no file |

Moving a server from local disk to S3:

1. Set `FCS_MEDIA__BACKEND=s3` and the `FCS_MEDIA__S3__*` settings, keeping
   `FCS_MEDIA__STORE_PATH` pointing at the old directory.
2. `fcs media copy-from-local` while the server still runs on local disk.
3. Restart the server with the new settings.
4. `fcs media copy-from-local` again, for files uploaded in between (only those
   are copied), then `fcs media check`.

### `fcs mock-oidc`

Runs the fake GitLab OIDC provider from `testing/mock_oidc.py` (needs the
`server` extra). Development and testing only.

| Option | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | Listen address |
| `--port` | `9000` | Listen port |
| `--issuer` | `http://<host>:<port>` | Issuer URL the homeserver uses |
| `--browser-url` | issuer | URL browsers are sent to, if different from the issuer |
| `--client-id` | `fcs` | Accepted client ID |
| `--client-secret` | `secret` | Accepted client secret |

## Dockerfile

The build has two stages. The first (`node:22-slim`) runs `npm ci` and
`npm run build` for the example client in `examples/vue-client`. The final
image is based on `python:3.13-slim`:

1. Installs `uv==0.11.32` from PyPI with pip.
2. Copies `pyproject.toml`, `uv.lock`, `README.md` and `src/`, then runs
   `uv sync --frozen --no-dev --extra all` (Postgres, Redis, uvicorn, testing
   helpers, agents, metrics, tracing, S3).
3. Copies `examples/demo` (the demo host app) and the built client to
   `/app/web`, and sets `DEMO_WEB_DIR=/app/web` for it. See
   `examples/demo/README.md`.
4. Creates user `fcs` (uid 10001) and a `/data` volume owned by it, and runs as
   that user.
5. Sets `FCS_DATABASE_URL=sqlite+aiosqlite:////data/fcs.db`,
   `FCS_SIGNING_KEY_PATH=/data/signing.key` and `FCS_MEDIA__STORE_PATH=/data/media`,
   so the database, the key (created on first start) and media all persist in
   the volume.
6. Exposes port 8008 and runs `fcs run --host 0.0.0.0 --port 8008`.

You still need to set at least `FCS_SERVER_NAME` and the `FCS_AUTH__...`
settings, and for production `FCS_DATABASE_URL` (Postgres) and `FCS_REDIS_URL`.

### Building behind a TLS-inspecting proxy

All three download steps mount an optional BuildKit secret `ca_bundle`. If
present, npm uses it through `NODE_EXTRA_CA_CERTS`, pip through `PIP_CERT` and
uv through `SSL_CERT_FILE`. The bundle is used only during those `RUN` steps
and is not copied into the image.

```sh
docker build --secret id=ca_bundle,src=/path/to/ca-bundle.crt -t fast-chat-server:dev .
```

The build needs only Docker Hub (base images), the npm registry and PyPI.

## docker-compose.yml

A local development stack for frontend teams.

| Service | Image | What it does |
|---|---|---|
| `homeserver` | built from the `Dockerfile` as `fast-chat-server:dev` | The server on `http://localhost:8008`, data in volume `fcs-data` |
| `mock-gitlab` | `fast-chat-server:dev` | `fcs mock-oidc` on port 9000 with `--issuer http://mock-gitlab:9000 --browser-url http://localhost:9000` |
| `postgres` | `postgres:16` | Database `fcs` (user and password `fcs`), volume `pg-data`, health check with `pg_isready` |
| `dragonfly` | `docker.dragonflydb.io/dragonflydb/dragonfly:latest` | The Redis-compatible bus |

The homeserver waits for Postgres to be healthy and for the other two to start.
Its environment:

| Variable | Value |
|---|---|
| `FCS_SERVER_NAME` | `localhost` |
| `FCS_PUBLIC_BASEURL` | `http://localhost:8008` |
| `FCS_DATABASE_URL` | `postgresql+asyncpg://fcs:fcs@postgres:5432/fcs` |
| `FCS_REDIS_URL` | `redis://dragonfly:6379/0` |
| `FCS_FEDERATION__MODE` | `disabled` |
| `FCS_AUTH__GITLAB__ISSUER` | `http://mock-gitlab:9000` |
| `FCS_AUTH__GITLAB__CLIENT_ID` / `CLIENT_SECRET` | `fcs` / `secret` |
| `FCS_AUTH__GITLAB__ALLOWED_GROUPS` | `["eng"]` |
| `FCS_AUTH__GITLAB__ADMIN_GROUPS` | `["eng/chat-admins"]` |
| `FCS_AUTH__SSO_REDIRECT_ALLOWLIST` | `["http://localhost:5173/*"]` |
| `FCS_CORS__ALLOW_ORIGINS` | `["http://localhost:5173"]` |
| `FCS_ENABLE_DOCS` | `true` |

So a frontend dev server must run on `http://localhost:5173`, or these two
variables must be changed. Mock users: `alice`, `bob` (allowed), `admin`
(allowed and admin), `carol` (rejected: only in `sales`).

```sh
docker compose up --build
# behind a TLS-inspecting proxy, build the image first, then:
docker build --secret id=ca_bundle,src=ca.crt -t fast-chat-server:dev .
docker compose up --no-build
```

The `mock-gitlab` service reuses the image built for `homeserver`, so build the
image before (or together with) starting it.

## Example: environment for a production-like deployment

```sh
FCS_SERVER_NAME=eng.corp.example
FCS_PUBLIC_BASEURL=https://eng.corp.example/chat
FCS_DATABASE_URL=postgresql+asyncpg://fcs:secret@db/fcs
FCS_REDIS_URL=redis://dragonfly:6379/0
FCS_SIGNING_KEY_PATH=/secrets/signing.key
FCS_FEDERATION__ALLOWLIST='["sales.corp.example"]'
FCS_AUTH__GITLAB__ISSUER=https://gitlab.corp.example
FCS_AUTH__GITLAB__CLIENT_ID=...
FCS_AUTH__GITLAB__CLIENT_SECRET_FILE=/secrets/gitlab-client-secret
FCS_AUTH__GITLAB__ALLOWED_GROUPS='["eng"]'
FCS_AUTH__GITLAB__ADMIN_GROUPS='["eng/chat-admins"]'
FCS_AUTH__SSO_REDIRECT_ALLOWLIST='["https://chat.eng.corp.example/*"]'
FCS_CORS__ALLOW_ORIGINS='["https://chat.eng.corp.example"]'
FCS_MEDIA__STORE_PATH=/data/media
```

When mounting into your own app with `matrix.install(app, client_prefix="/chat")`,
the prefix is a code argument, not a setting; keep `public_baseurl` consistent
with it.

## Tests

- `tests/integration/test_app.py::test_settings_from_env`: nested environment
  variables, JSON lists, `federation_public_host`, signing key file creation.
- `tests/integration/test_app.py::test_settings_validation`: invalid server
  name, room version and allowlist entry.
- `tests/unit/test_cli.py`: `gen-key` to stdout, `gen-key -o` mode `0600` and
  refusal to overwrite, `migrate` against a SQLite file, `retire-key` output.
- `tests/integration/test_password_login.py::test_cli_user_commands`: `fcs user`.
- `tests/integration/test_media.py`: `fcs media copy-from-local`, `check` and
  `purge-remote`.
