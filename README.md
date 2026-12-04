# fast-chat-server

A [Matrix](https://spec.matrix.org) homeserver packaged as a mountable FastAPI
sub-application. It's built for small deployments (departments inside a large
company): each department runs its own server, servers federate with each other,
and frontend teams build their own clients with `matrix-js-sdk`.

- **Storage:** SQLite (single process, zero ops) or Postgres (multiple workers).
- **Optional Redis or Dragonfly** for shared caches and cross-worker notifications.
- **Login:** GitLab SSO (planned for Phase 1).
- **LLM agents** defined in Python on top of Pydantic AI (planned for Phase 3).

See [`docs/PLAN.md`](docs/PLAN.md) for the design, decisions and roadmap.

> **Status: Phase 0 (foundations).** The protocol core (canonical JSON, signing,
> hashing, redaction, identifiers), storage, the bus and the mountable app shell
> are in place. Login, rooms, sync and federation are not implemented yet.

## Mounting into an existing FastAPI app

```python
from fastapi import FastAPI
from fast_chat_server import MatrixServer, Settings

app = FastAPI()

matrix = MatrixServer(
    Settings(
        server_name="eng.corp.example",
        database_url="postgresql+asyncpg://fcs:secret@db/fcs",
        signing_key_path="/secrets/signing.key",   # created on first start if missing
        redis_url="redis://dragonfly:6379/0",       # optional
    )
)
matrix.install(app, client_prefix="/chat")
```

`install()` mounts these paths, ahead of the host's own routes:

| Path | Purpose |
|---|---|
| `/.well-known/matrix/*` | discovery for clients and servers |
| `/chat/_matrix/client/*` | Client-Server API (the prefix is up to you) |
| `/_matrix/key/*` | this server's signing keys |
| `/_matrix/federation/*` | Server-Server API |

Matrix requires the well-known, key and federation paths at the domain root, so
only the client API takes the prefix. The server starts and stops with the host
app's lifespan. Matrix routes have their own error handlers and CORS settings, so
the host app's middleware choices don't change the Matrix wire format.

## Running standalone

```bash
pip install 'fast-chat-server[all]'
export FCS_SERVER_NAME=eng.corp.example
export FCS_DATABASE_URL=sqlite+aiosqlite:///./fcs.db
export FCS_SIGNING_KEY_PATH=./signing.key
fcs run --host 0.0.0.0 --port 8008
```

Other commands: `fcs migrate` applies database migrations (they also run at
startup unless `FCS_AUTO_MIGRATE=false`), and `fcs gen-key` creates a signing key.

## Configuration

All settings can be passed to `Settings(...)` or set as `FCS_*` environment
variables. Nested settings use `__`, for example `FCS_FEDERATION__MODE=open`.
See `src/fast_chat_server/settings.py` for the full list.

| Setting | Default | Notes |
|---|---|---|
| `server_name` | (required) | the domain in user IDs, e.g. `@alice:eng.corp.example` |
| `public_baseurl` | `https://<server_name><prefix>` | the client base URL in `.well-known` |
| `database_url` | `sqlite+aiosqlite:///./fcs.db` | or `postgresql+asyncpg://...` |
| `redis_url` | unset | Redis or Dragonfly. Without it, everything runs in-process |
| `signing_key_path` / `signing_key` | ephemeral key, with a warning | always set this in production |
| `federation.mode` | `allowlist` | `allowlist`, `open` or `disabled` |
| `federation.allowlist` | `[]` | other department servers |
| `cors.allow_origins` | `["*"]` | narrow this to your frontends' origins |
| `encryption` | `disabled` | no end-to-end encrypted rooms in v1 |

## Development

```bash
uv sync --all-extras
uv run pytest                    # SQLite + in-memory bus
uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy
```

To also run every database and bus test against real services:

```bash
export FCS_TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/fcs_test
export FCS_TEST_REDIS_URL=redis://localhost:6379/0      # Redis or Dragonfly
uv run pytest
```

The Postgres test database is wiped before each test, so use a dedicated
database. CI runs the matrix {SQLite, Postgres} × {in-memory, Redis, Dragonfly}.

To create a migration after changing `storage/models.py`:

```bash
FCS_DATABASE_URL=sqlite+aiosqlite:///./dev.db uv run alembic upgrade head
FCS_DATABASE_URL=sqlite+aiosqlite:///./dev.db uv run alembic revision --autogenerate -m "..."
```

`tests/unit/storage` fails if the migrations and the models drift apart.
