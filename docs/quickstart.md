# Quick start

For developers. New to Python or to running servers? Follow
[Getting started, step by step](getting-started.md) instead.

Four ways in, from least to most work:

0. [From PyPI, with passwords](#0-from-pypi-with-passwords-no-docker-no-checkout):
   `pip install`, one admin, `fcs run`.
1. [See it running](#1-see-it-running-docker): the demo, one command.
2. [Run the demo from a checkout](#2-run-the-demo-from-a-checkout-no-docker),
   without Docker.
3. [Add it to your own FastAPI app](#3-add-it-to-your-own-fastapi-app), with an
   agent, and chat with it from the example client.

Sections 1 to 3 use the built-in mock GitLab (`fcs mock-oidc`), which has no
passwords: you pick a user from a list. Swap in real GitLab when you deploy (see
[Going further](#going-further)).

## 0. From PyPI, with passwords (no Docker, no checkout)

Needs Python 3.11+.

```bash
python -m venv .venv && . .venv/bin/activate
pip install 'fast-chat-server[server]'
export FCS_SERVER_NAME=localhost FCS_AUTH__PASSWORD_LOGIN=true
export FCS_SIGNING_KEY_PATH=./signing.key
fcs user add admin --admin      # asks for a password twice
fcs run                         # http://localhost:8008
```

Open http://localhost:8008 and sign in as `admin`. The web client comes with the
package; the data is SQLite (`fcs.db`) and files (`media_store/`) in the current
directory. To add people:

- **As the admin:** *Server admin > Users > Create user* in the web client, or
  `fcs user add NAME` on the command line.
- **Self sign-up:** restart with `FCS_AUTH__REGISTRATION=open`; the login page
  then has "Create an account". Only do this where you trust everyone who can
  reach the server.

There are no agents in this setup; section 3 adds one.

## 1. See it running (Docker)

```bash
git clone https://github.com/hanku4u/fast-chat-server.git
cd fast-chat-server
docker compose -f examples/demo/docker-compose.yml up --build
```

This starts two department servers that federate with each other, each with
the example web client and two scripted agents (no LLM key needed):

| Server | Open | Sign in as |
|---|---|---|
| `eng.localhost` | http://localhost:8008 | `alice`, `bob` or `admin` |
| `sales.localhost` | http://localhost:8009 | `carol` |

Try a direct chat with **Helpdesk** ("what time is it?", "open a ticket: the
printer is jammed"), or invite `@carol:sales.localhost` to a room on eng.
[`examples/demo/README.md`](../examples/demo/README.md) has a longer tour.

## 2. Run the demo from a checkout (no Docker)

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/) and Node 22.

```bash
git clone https://github.com/hanku4u/fast-chat-server.git
cd fast-chat-server
uv sync --all-extras
(cd examples/vue-client && npm ci && npm run build)
uv run fcs mock-oidc --port 9000 &
FCS_SERVER_NAME=localhost FCS_PUBLIC_BASEURL=http://localhost:8008/chat \
FCS_AUTH__GITLAB__ISSUER=http://localhost:9000 FCS_AUTH__GITLAB__CLIENT_ID=fcs \
FCS_AUTH__GITLAB__CLIENT_SECRET=secret \
FCS_AUTH__SSO_REDIRECT_ALLOWLIST='["http://localhost:8008/*"]' \
uv run python examples/demo/server.py
```

Open http://localhost:8008 and sign in as anyone. One server only, so no
federation; the data goes to `fcs.db` and `media_store/` in the current
directory.

**Without the mock GitLab:** add `FCS_AUTH__DEV_LOGIN=true` and leave out the
`FCS_AUTH__GITLAB__*` lines and the `fcs mock-oidc` step. The login page then
offers "Continue as a temporary user": each click makes a new user with a random
name. For local development only (see `auth.dev_login` in
[configuration.md](configuration.md)).

## 3. Add it to your own FastAPI app

Install the package with the agents and server extras into your project (the
server extra brings uvicorn, used below and by `fcs mock-oidc`):

```bash
pip install 'fast-chat-server[agents,server]'
```

Save this as `app.py`:

```python
from fastapi import FastAPI
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from fast_chat_server import MatrixServer, Settings
from fast_chat_server.agents import MatrixAgent, on

settings = Settings(
    server_name="localhost",  # the domain in user IDs: @alice:localhost
    public_baseurl="http://localhost:8008/chat",
    database_url="sqlite+aiosqlite:///./chat.db",
    signing_key_path="./signing.key",  # created on first start
    auth={
        "gitlab": {
            "issuer": "http://localhost:9000",  # the mock GitLab
            "client_id": "fcs",
            "client_secret": "secret",
        },
        "sso_redirect_allowlist": ["http://localhost:5173/*"],
    },
    cors={"allow_origins": ["http://localhost:5173"]},
)
matrix = MatrixServer(settings)


def echo(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """A stand-in model that repeats the last message. No API key needed."""
    text = messages[-1].parts[-1].content
    return ModelResponse(parts=[TextPart(f"You said: {text}")])


matrix.agents.register(
    MatrixAgent(
        localpart="echo",  # becomes @echo:localhost
        display_name="Echo",
        model=FunctionModel(echo),
        triggers=[on.direct_message(), on.mention()],
    )
)

app = FastAPI()
matrix.install(app, client_prefix="/chat")
```

Start the mock GitLab and your app, in two terminals:

```bash
fcs mock-oidc --port 9000
uvicorn app:app --port 8008 --timeout-graceful-shutdown 5
```

(On Ctrl+C the server ends open `/sync` long-polls at once, so shutdown is quick;
`--timeout-graceful-shutdown` caps how long anything else still running may
hold it up. `fcs run` sets it for you.)

Check it answers:

```bash
curl http://localhost:8008/chat/_matrix/client/versions
curl http://localhost:8008/.well-known/matrix/client
# {"m.homeserver":{"base_url":"http://localhost:8008/chat"}}
```

Now chat with it from the example client, in a third terminal from a checkout of
this repository:

```bash
cd examples/vue-client
npm ci
VITE_HOMESERVER_URL=http://localhost:8008/chat npm run dev
```

Open http://localhost:5173, click **Sign in with GitLab**, pick Alice, then
click **Echo** under *Agents*. Send "hello" and it answers "You said: Alice
Anders: hello" (the agent sees each message with the sender's name in front).
Any [matrix-js-sdk](https://github.com/matrix-org/matrix-js-sdk) client works the
same way: see the [frontend guide](frontend-guide.md).

### Use a real model

Replace `FunctionModel(echo)` with any Pydantic AI model name, set its API key,
and give the agent instructions and tools:

```python
from pydantic_ai import RunContext
from fast_chat_server.agents import AgentContext

helper = MatrixAgent(
    localpart="helper",
    model="anthropic:claude-sonnet-5-5",  # needs ANTHROPIC_API_KEY and pydantic-ai's anthropic extra
    instructions="You help the Engineering department. Be brief.",
    triggers=[on.direct_message(), on.mention()],
)


@helper.tool
async def who_is_here(ctx: RunContext[AgentContext[None]]) -> str:
    """List the room's members."""
    return ", ".join(await ctx.deps.room.members())


matrix.agents.register(helper)
```

[agents.md](agents.md) covers triggers, history, tools that need a human's
approval, rate limits and testing agents without a model.

## Going further

| To | Read |
|---|---|
| Use real GitLab (and limit who may sign in with `allowed_groups`) | [README: Login with GitLab](../README.md#login-with-gitlab), [authentication.md](authentication.md) |
| Run on Postgres and Redis, several workers, in Docker | [configuration.md](configuration.md) |
| Federate with other departments | [README: Federation](../README.md#federation-between-departments), [federation.md](federation.md) |
| Build a frontend | [frontend-guide.md](frontend-guide.md), [`examples/vue-client`](../examples/vue-client) |
| Agent tools for GitLab, Jira, Confluence | [company-tools.md](company-tools.md), [`examples/company_tools`](../examples/company_tools) |
| Metrics, tracing and the admin API | [observability.md](observability.md), [admin.md](admin.md) |
| Know what's missing | [ROADMAP.md](ROADMAP.md) |

Before production, at least: set `allowed_groups`, keep the signing key file
safe and backed up, narrow `cors.allow_origins` and `sso_redirect_allowlist` to
your frontends, and use Postgres.
