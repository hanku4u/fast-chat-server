# Testing

The suite has three layers. Most tests are integration tests that drive real
`MatrixServer` instances through HTTP in-process, including the full GitLab SSO
login against a mock OIDC provider. No network, Docker or real GitLab is needed
for the default run.

## Running the tests

```bash
uv sync --all-extras        # extras matter: without them agent, metrics and
                            # tracing tests are skipped, not failed
uv run pytest -q            # SQLite + in-memory bus
uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy
```

Always sync with `--all-extras`. A plain `uv sync` removes the optional
dependencies, and the tests that need them skip quietly (`pytest.importorskip`),
which can hide a failure.

### Postgres and Redis or Dragonfly

Backends are chosen with environment variables (`tests/conftest.py`):

| Variable | Effect |
|---|---|
| `FCS_TEST_DATABASE_URL` | A Postgres URL, e.g. `postgresql+asyncpg://postgres:postgres@localhost:5432/fcs_test`. Tests using the `database_url`/`db`/`hs` fixtures run twice, on SQLite and on Postgres. The `public` schema is dropped and recreated before each test, so use a throwaway database. In the two-server `servers` fixture, `sales` uses Postgres and `eng` SQLite. |
| `FCS_TEST_REDIS_URL` | A Redis or Dragonfly URL. The bus tests run against it and the `hs` fixture uses it as `redis_url`. The selected DB index is flushed before each test. Without it, Redis tests are skipped. |
| `FCS_TEST_S3_ENDPOINT` | An S3-compatible endpoint (MinIO, Ceph RGW...), with `FCS_TEST_S3_ACCESS_KEY` and `FCS_TEST_S3_SECRET_KEY`. The S3 media store tests create a new bucket per test on it. Without it they run against moto's S3 server in the test process (the `moto[server]` dev dependency). |

SQLite tests use a temporary file per test, not `:memory:`: in-memory SQLite
shares one connection between sessions, which background tasks can disturb.

## Layout

| Directory | What it covers |
|---|---|
| `tests/unit/core/test_auth_rules.py` | Authorization rules for room versions 10 and 11, on hand-built state. |
| `tests/unit/core/test_core_misc.py` | Canonical JSON, base64, signing keys, event IDs, server/user/room IDs, room versions; canonical JSON and signatures against matrix.org's `canonicaljson` and `signedjson` (differential tests; dev dependencies only). |
| `tests/unit/core/test_old_room_versions.py` | Rules for room versions 1-5: floats and large integers, malformed PDUs, the `m.room.aliases` rule. |
| `tests/unit/core/test_redaction.py` | Redaction algorithm per room version. |
| `tests/unit/core/test_redirects.py` | SSO redirect allowlist patterns and matching (`core/redirects.py`). |
| `tests/unit/core/test_signing_spec_vectors.py` | Signing JSON and events against the examples in the Matrix spec. |
| `tests/unit/core/test_state_res.py` | State resolution v2 on the classic scenarios (ban vs power levels, join-rule evasion, topic resets, mainline ordering). |
| `tests/unit/storage/test_storage.py` | `Database`, models against migrations, and stream allocation on SQLite and Postgres. |
| `tests/unit/test_bus.py` | Memory and Redis bus implementations. |
| `tests/unit/test_cli.py` | The `fcs` command: `gen-key`, `retire-key`, `migrate`. |
| `tests/unit/test_artifacts.py` | The artifact event format: the content of a version, malformed `fcs.artifact` fields, file names from titles. |
| `tests/unit/test_media_store.py` | The `MediaStore` backends (local and S3) against the same tests: round trips, missing files, replacing, listing keys, bad keys. |
| `tests/unit/test_media_store_s3.py` | What only the S3 store does: multipart uploads (and aborting failed ones), the key prefix, presigned URLs, settings. |
| `tests/unit/test_multipart.py` | The federation media `multipart/mixed` reader and writer, including Synapse-style bodies, redirects and size limits. |
| `tests/integration/test_app.py` | Mounting, prefixes, well-known, versions, lifespan. |
| `tests/integration/test_login.py` | SSO flow, group checks, tokens, refresh, logout. |
| `tests/integration/test_rooms.py` | Rooms, messages, sync (including long polls ending when shutdown begins), state, media and the rest of the client API. |
| `tests/integration/test_media.py` | Media through the `MediaStore` interface: streamed downloads, missing files, failed stores, the S3 backend and its redirects, remote copies in S3, `fcs media copy-from-local`, `check` and `purge-remote`. |
| `tests/integration/test_federated_media.py` | Media across servers: fetching and keeping copies, concurrent requests sharing one fetch, the federation endpoint, failures, redirects, the legacy fallback, expiry, and the remote media admin API. |
| `tests/integration/test_federation.py` | Two servers: discovery, keys, joins, invites, messages, partitions and recovery. |
| `tests/integration/test_federation_backfill.py` | History backfill after a remote join. |
| `tests/integration/test_federation_fixes.py` | Regression tests for federation bugs #17–#28: extremities, redactions, failing `/state_ids`, bad EDUs, duplicate transactions, EDU retries, new destinations, the stream-position race, key rotation, outlier prev events. |
| `tests/integration/test_security.py` | Regression tests for the security bugs #5–#16. |
| `tests/integration/test_agents.py` | The Pydantic AI agent runtime with `FunctionModel`/`TestModel`, including formatted (Markdown) answers, files tools send, and documents (artifacts) with versions and editing sessions. |
| `tests/integration/test_agent_providers.py` | Agents on people's own LLM providers, against a fake OpenAI-compatible server: needing a provider, who pays, server-paid agents, the credentials key, keys staying with their base URL, public base URLs, approvals, admin removal and deactivation. |
| `tests/integration/test_agent_connections.py` | Connections to company services, against fake services: the account API, token checks and auth schemes, tools acting with the asker's token, refused tokens, undeclared connections, approvals by the requester, admin removal and deactivation, settings validation. |
| `tests/integration/test_example_company_tools.py` | The example GitLab, Jira and Confluence tools (`examples/company_tools`) run by an agent against fake services: requests, results, approvals by the requester, errors. |
| `tests/integration/test_agents_fixes.py` | Regression tests for agent bugs #29–#35: event triggers, approval failures, cancellation and crashes, remote approvers, thread fallbacks, run metrics. |
| `tests/integration/test_api_ops_fixes.py` | Regression tests for ops, media and API bugs #37–#48: the Docker database path, the removed `--workers` option, startup cleanup, late agent registration, streamed uploads and quotas, 400s for bad input, `/forget`, `publicRooms` totals, remote alias servers. |
| `tests/integration/test_admin.py` | The admin API. |
| `tests/integration/test_password_login.py` | `auth.password_login`: off by default; admin-created users; sign-in by name, case and full ID; same answer for wrong password and unknown user; deactivated users; the lockout; open registration and name checks; with `dev_login`; password changes signing out other devices; admin password resets and admin rights; the `fcs user` commands; the standalone app serving the bundled client. |
| `tests/integration/test_dev_login.py` | `auth.dev_login`: off by default, the dummy-auth registration flow, random temporary users, `inhibit_login`, guests refused, and use without GitLab. |
| `tests/integration/test_spaces.py` | Spaces: `/v1/rooms/{id}/hierarchy` ordering, who may see which rooms, joining restricted rooms, removed and suggested children, nesting, depth and paging. |
| `tests/integration/test_openapi.py` | The OpenAPI docs declare the access token; auth errors are unchanged. |
| `tests/integration/test_observability.py` | Prometheus samples, the metrics bearer token, a trace that crosses two servers, agent metrics and spans, and the persisted-events counter skipping rejected and duplicate events. |
| `tests/e2e/test_matrix_js_sdk.py` | `matrix-js-sdk` (Node, `tests/e2e/js/e2e.mjs`) against a real `fcs run` process. |

## The test harness (`fast_chat_server.testing`)

The harness ships in the package so host applications can test their own
integration with it.

### `TestHomeserver`

```python
from fast_chat_server.testing.harness import TestHomeserver

async with TestHomeserver() as hs:
    alice = await hs.login("alice")
    room = await alice.create_room(name="Test")
    await alice.send(room, "hello")
    events = await alice.messages(room)
```

It builds `Settings` with test defaults, merges your keyword overrides into them
(nested dictionaries are merged, so `auth={"gitlab": {"allowed_groups": [...]}}`
keeps the other GitLab settings), installs the server into a fresh FastAPI app
under the prefix `/chat`, and runs the lifespan with `asgi_lifespan`.

Defaults: server name `eng.corp.example`, a temporary SQLite file, a generated
signing key, GitLab issuer `https://gitlab.test` with `allowed_groups=["eng"]`
and `admin_groups=["eng/chat-admins"]`, a temporary media directory.

Useful members:

| Member | Purpose |
|---|---|
| `login(username, refresh=False)` | Runs the browser SSO redirect, the mock GitLab authorize step, the callback, then `m.login.token`. Returns a `MatrixTestClient`. |
| `anonymous()` | A client without a token. |
| `server` | The `MatrixServer`, for reaching into services in assertions. |
| `agents_idle(timeout)` | Waits until the agent runtime has finished all work. |
| `agents=[...]` (constructor) | Registers `MatrixAgent`s before startup. |
| `agent_settings={...}` (constructor) | The `agents` settings (the `agents` keyword is taken by the list of agents). |

### `MatrixTestClient`

A thin wrapper over an `httpx.AsyncClient`. Paths that don't start with `/_` or
`/chat` are prefixed with `/chat/_matrix/client`, so `alice.get("/v3/account/whoami")`
works. Non-2xx responses raise `MatrixTestError` with `status`, `body` and
`errcode`. Helpers: `get`, `post`, `put`, `request`, `send`, `messages`,
`create_room`, `sync`.

### Mock GitLab (`testing/mock_oidc.py`)

`create_mock_oidc_app(issuer, users=...)` is a small OIDC provider with
discovery, JWKS, authorize, token and userinfo endpoints. It signs in whoever is
named in `login_hint` (or shows a picker). The default users:

| Username | Groups | Notes |
|---|---|---|
| `alice` | `eng`, `eng/platform` | |
| `bob` | `eng` | |
| `carol` | `sales` | not allowed on the default test server |
| `admin` | `eng`, `eng/chat-admins` | server admin |

Pass `users=[MockUser(...)]` for other cases. `fcs mock-oidc` runs the same app
for local development and the Docker Compose stack. It is not for production.

### `FederationNetwork`

Several in-process servers that federate through a `RoutingTransport`, which
sends each outgoing request to the ASGI app registered for its host name. They
discover each other through `/.well-known/matrix/server` like real servers and
share one mock GitLab.

```python
net = FederationNetwork()
eng = net.homeserver("eng.corp.example")
sales = net.homeserver("sales.corp.example", auth={"gitlab": {"allowed_groups": ["sales"]}})
async with eng, sales:
    ...
    await net.settle()        # wait until federation and agent work is idle
    net.partition("sales.corp.example")   # requests to sales now fail
    net.heal("sales.corp.example")        # and work again; senders retry at once
```

`net.homeserver()` defaults federation to `mode="open"` with short retry delays
(0.05 s initial, 0.2 s max). The `servers` fixture in
`tests/integration/conftest.py` gives `(net, eng, sales)`.

`settle()` calls `federation.outbound.wait_idle()` and `agents_idle()` on every
server, three rounds, since one server's delivery can cause work on another.
Prefer it to sleeping.

## CI (`.github/workflows/ci.yml`)

| Job | What it runs |
|---|---|
| `lint` | ruff check, ruff format check, mypy (strict settings from `pyproject.toml`) |
| `test` | pytest on six combinations: Python 3.11 and 3.13 on SQLite with the memory bus; 3.13 with SQLite + Redis, Postgres 16 + memory, Postgres + Redis, Postgres + Dragonfly |
| `e2e` | `npm ci` in `tests/e2e/js`, then `pytest tests/e2e` (matrix-js-sdk) |
| `example-client` | `npm ci && npm run build` in `examples/vue-client`, then the browser tests (`npm run test:browser`, Playwright Chromium); screenshots and server logs are uploaded when they fail |

CI runs on pushes to branches and on pull requests. Tag pushes don't trigger it
directly: `release.yml` calls it (`workflow_call`) and publishes only if every
job passes (see [releasing.md](releasing.md)).

pytest runs with `asyncio_mode = "auto"`, and deprecation warnings raised from
`fast_chat_server` are errors.

## End-to-end test

`tests/e2e/test_matrix_js_sdk.py` starts the mock OIDC provider and a real
server process on free ports, then runs `tests/e2e/js/e2e.mjs`, which logs in
through SSO with `matrix-js-sdk` and exercises rooms, invites, messages, typing, receipts,
profile changes, media, redaction and back-pagination through the SDK. It is skipped
unless `node` is installed and `npm ci` has been run in `tests/e2e/js`.

## Browser tests (example client)

`examples/vue-client/tests/run.mjs` starts the mock GitLab and two demo servers
(`examples/demo/server.py`, SQLite, federating with each other) as processes,
then drives the built client in Chromium through six scenarios: one server
(messaging, media, agents with tool approval, admin console), federation
(cross-server invite, history before the join, an agent answering a remote
user), an agent on people's own AI providers (against a fake
OpenAI-compatible server the harness runs), an agent that works with a
company service as the person who asks (against a fake Jira), editing
documents (artifacts) one person at a time, and a phone-sized layout. Run them with `npm run build && npm run test:browser` in
`examples/vue-client`; see its README for options.

## Writing tests

- Test through HTTP with the harness where possible; reach into
  `hs.server.<service>` only to set up state that has no API or to assert on it.
- For anything federated, use `FederationNetwork` and `settle()`; never
  `asyncio.sleep` to wait for delivery.
- Background work must be awaited with the `wait_idle` helpers. They wait on
  pending tasks with `asyncio.wait`; gathering already finished tasks does not
  yield to the event loop and can spin.
- Agents: use Pydantic AI's `FunctionModel` or `TestModel`; no real LLM calls.
- New migrations: run the suite with `FCS_TEST_DATABASE_URL` set, since SQLite and
  Postgres differ in types and locking.
- Check a fix with a mutation: break the code it protects and confirm the test
  fails.

## Not covered yet

There is no Complement run, no test against a real GitLab, no interoperability
test with Synapse or another homeserver, and no load test. See the
[roadmap](ROADMAP.md).
