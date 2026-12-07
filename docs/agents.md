# LLM agents

This document describes `src/fast_chat_server/agents/`: how an LLM agent becomes a
Matrix user, when it runs, what its tools can do, and how runs are recorded,
approved and observed. The code is the source of truth; `docs/PLAN.md` section 7
describes the original target design, and some of it is not built (see
[Limitations](#limitations)).

## Overview

An agent is a local Matrix user (for example `@helpdesk:eng.corp.example`) backed
by a Pydantic AI `Agent`. The server creates the user, joins rooms when the agent
is invited, watches every event this process persists, and runs the model when
one of the agent's triggers matches. Replies are ordinary `m.room.message` events
sent through the same event pipeline as any user message, so they reach every
client and federate like any other event.

| File | Contents |
|---|---|
| `agents/agent.py` | `MatrixAgent`: configuration plus the wrapped `pydantic_ai.Agent` |
| `agents/triggers.py` | `Trigger`, `TriggerInput` and the `on.*` constructors |
| `agents/context.py` | `AgentContext` (`ctx.deps` in tools) and `RoomHandle` |
| `agents/artifacts.py` | `Artifact`, `Editor`: documents shared in a room, their versions and who is editing them |
| `agents/documents.py` | The `create_document`, `update_document` and `read_document` tools and the documents part of the instructions (`artifacts=True`) |
| `agents/formatting.py` | Markdown to the HTML `formatted_body` of agent messages |
| `agents/history.py` | room events to Pydantic AI `ModelMessage`s |
| `agents/runtime.py` | `AgentRuntime`: provisioning, dispatch, runs, approvals, run records |
| `agents/api.py` | `GET .../_fcs/v1/agents`, the agent catalogue; `.../_fcs/v1/account/llm`, the caller's own provider; `.../_fcs/v1/account/connections`, their connections to company services |
| `services/llm_providers.py` | `LlmProviderService` (`server.llm`): people's providers, base URL checks |
| `services/connections.py` | `ConnectionsService` (`server.connections`): people's connections to company services, `ServiceConnection`, `ConnectionNeeded` |
| `services/secrets.py` | `SecretBox` (`server.secrets`): encrypts provider keys and connection tokens with `agents.credentials_key` |

## Enabling agents

Install the extra: `pip install 'fast-chat-server[agents]'` (it pulls in
`pydantic-ai-slim[openai]>=1.0`: the OpenAI SDK is what people's own providers
run on; and `markdown-it-py`, which renders agents' answers as HTML). Other model provider packages (for example the Anthropic SDK) are not
included; install what your agents' own models need.

Register agents on the `MatrixServer`:

```python
matrix.agents.register(helpdesk)
```

`MatrixServer.agents` (in `app.py`) creates the `AgentRuntime` lazily on first
access. The runtime's constructor registers the catalogue router with
`server.add_fcs_router()`, a startup hook, a shutdown hook and an event listener.
`add_fcs_router()` also works after `install()` (it adds the routes to the
already mounted app), so `matrix.agents` may be first used before or after
`install()`. It raises `RuntimeError` if first used once the server has started:
**register agents before the host app starts**.

`register()` sets `agent.user_id` to `@<localpart>:<server_name>` and raises
`ValueError` if that user ID is already registered. Registering after startup is
supported by the runtime (it provisions the user in the background), but only if
the runtime already existed before startup. At startup (or on a later
`register()`), an agent whose `connections` aren't in `agents.connections`, or
one on people's providers without `agents.credentials_key`, raises
`RuntimeError`.

## `MatrixAgent`

`MatrixAgent(...)` takes keyword arguments only.

| Argument | Default | Meaning |
|---|---|---|
| `localpart` | required | User ID local part; validated with `UserID.parse(..., strict=True)` |
| `model` | `None` | Any Pydantic AI model name or `Model` instance. Model checks are deferred (`defer_model_check=True`) |
| `instructions` | `None` | System instructions passed to the Pydantic AI `Agent` |
| `display_name` | `localpart` | Profile display name; also used by the mention trigger |
| `description` | `""` | Shown in the agent catalogue |
| `avatar_url` | `None` | Set on the user's profile when provisioned |
| `triggers` | `[on.mention(), on.direct_message()]` | When to respond |
| `deps_factory` | `None` | Builds your dependencies per run (sync or async); exposed as `ctx.deps.app` |
| `history_limit` | `30` | Maximum earlier messages given to the model |
| `reply_mode` | `"auto"` | `"thread"`, `"reply"`, `"message"` or `"auto"` |
| `allowed_rooms` | `None` | A list of room IDs or a predicate `room_id -> bool`; `None` allows all rooms |
| `trust_remote_users` | `False` | Accept invites from and respond to users on other servers |
| `approval_power_level` | `50` | Power level needed to approve tool calls (with `approval_by="power_level"`), or to deny them |
| `auto_join` | `True` | Join rooms when invited |
| `max_runs_per_minute` | `20` | Per agent and room; triggers beyond it are dropped |
| `usage_limits` | `None` | Pydantic AI `UsageLimits` applied to every run |
| `markdown` | `True` | Send answers with their Markdown rendered as HTML (`formatted_body`), see [Formatted answers](#formatted-answers) |
| `credentials` | `None` | `"server"`: run on `model` (the operator's key). `"user"`: run on the provider and model of the person asking ([People's own providers](#peoples-own-providers)); `model` is then not used. `None`: the `agents.credentials` setting |
| `connections` | `()` | Ids of company services (`agents.connections`) the agent needs; people who haven't connected them are asked to first ([Connections](#connections-to-company-services)) |
| `approval_by` | `None` | Who may approve tool calls: `"power_level"` (anyone with `approval_power_level`) or `"requester"` (only the person who asked). `None`: `"requester"` for agents with `connections`, else `"power_level"` |
| `artifacts` | `False` | Let the model write documents people can open, download and edit: it gets `create_document`, `update_document` and `read_document`, and the room's documents in its instructions ([Documents](#documents-artifacts)) |
| `agent` | `None` | Adopt an existing `pydantic_ai.Agent` instead of creating one |
| `**agent_kwargs` | | Forwarded to `pydantic_ai.Agent(...)` when `agent` is not given |

The wrapped agent is available as `.agent`. `MatrixAgent.from_agent(agent,
localpart=..., **kwargs)` is shorthand for passing `agent=`. When you adopt an
existing agent, `model`, `instructions` and `agent_kwargs` are ignored; the
existing agent's tools come along.

`@my_agent.tool` and `@my_agent.tool_plain` delegate to the wrapped agent, with or
without arguments, so the full Pydantic AI tool API applies, including
`requires_approval=True`.

Other members used by the runtime and the catalogue: `model_name` (the model's
`model_name` attribute, or `str(model)`), `room_allowed(room_id)`,
`build_app_deps(ctx)`, `extra_toolsets()` (the document tools, with
`artifacts=True`) and `tools_summary()` (name, description and
`requires_approval` for every tool in the agent's toolsets and its extra ones).

## Triggers (`triggers.py`)

Triggers are cheap synchronous checks; no model call is made to decide whether
to answer. Each receives a `TriggerInput` with the `event`, the agent's user ID
and display name, and the number of joined members in the room. The runtime
uses the **first** matching trigger in the agent's list.

| Constructor | Matches | Catalogue description |
|---|---|---|
| `on.mention()` | An `m.room.message` whose `m.mentions.user_ids` contains the agent, or whose body contains the full user ID, `@localpart` or the display name as a whole word (case-insensitive) | `mention` |
| `on.direct_message()` | An `m.room.message` in a room with exactly 2 joined members | `direct message` |
| `on.command(prefix)` | An `m.room.message` whose stripped body equals `prefix` or starts with `prefix + " "` | `command <prefix>` |
| `on.message()` | Every `m.room.message` | `every message` |
| `on.event(type, predicate=None)` | Any event of `type` for which `predicate(event)` is true (or always, without a predicate) | `event <type>` |

A trigger can rewrite the prompt with `strip(body, data)`. Only `on.command`
does: it removes the prefix (if nothing is left, the original body is kept). To
write your own trigger, subclass `Trigger`, set `description`, and implement
`matches()` (and optionally `strip()`).

Note that with the default display name (the localpart), the mention trigger
also matches the bare localpart as a word, for example "helper, restart the api".

## People's own providers

By default every agent runs on the model it was registered with, so the
operator pays for everyone's tokens. With `agents.credentials = "user"` (or
`MatrixAgent(credentials="user")` for one agent), agents run on the LLM provider
of **the person who asked** instead, which they set up in their own settings. An
agent with `credentials="server"` keeps running on the operator's model, so one
server can have both.

### Setting up

The operator sets `agents.credentials_key` (32 random bytes, base64:
`openssl rand -base64 32`, or `agents.credentials_key_file` holding them),
which encrypts the keys people save. The server
refuses to start without it when any agent uses `user`. Then they choose what
people may pick (`docs/configuration.md`, `agents`):

- **OpenAI** (`agents.openai`, on by default): `https://api.openai.com/v1`, with
  the person's API key.
- **OpenAI-compatible servers** listed in `agents.allowed_base_urls`, such as a
  self-hosted Ollama, vLLM or LiteLLM proxy. They may be on private networks,
  since an admin listed them. Their key is optional.
- With `agents.allow_public_base_urls`, any other `https` base URL a person
  enters, as long as its host resolves to public addresses only.

A person picks the provider, base URL, model and key. Every agent that runs on
people's providers then uses that model for them; the agent's own `model` is
not used.

### Who pays

The person whose event started the run: the sender of the mention, direct
message or command. In a group room each person pays for their own questions.
A run that pauses for a [tool approval](#approvals) resumes on the original
requester's provider, whoever approves it.

Someone without a provider (or whose saved key can no longer be read) gets an
`m.notice` instead of an answer, mentioning them:

```json
{"msgtype": "m.notice", "body": "Alice: Helper runs on your own AI provider. Set one up in your settings (AI provider) to use it.",
 "m.mentions": {"user_ids": ["@alice:eng.corp.example"]},
 "fcs.agent": {"agent": "@helper:eng.corp.example", "model": null, "status": "needs_provider", "user": "@alice:eng.corp.example"}}
```

It is a reply to their message (in the thread, if they asked in one), sent at
most once an hour per agent, room and person (a lease on the bus,
so across workers too); nothing is recorded in `agent_runs`. If the requester
removed their provider while a run waited for approval, the approval ends the
run as `error`/`no provider` and the notice is sent.

People on other servers set up providers on their own server, not here, so
agents on people's providers never run for them (they get a notice saying so,
if the agent has `trust_remote_users`).

### Keys

- Stored in `user_llm_providers` (migration `0010`), encrypted with
  XChaCha20-Poly1305 under `agents.credentials_key`, with the user ID as
  associated data (a row copied to another user doesn't decrypt).
- Never returned by any API once saved: the account API shows the last four
  characters (keys of 8 characters or more), the admin API not even those. They are not in logs, run records,
  traces or messages.
- A saved key is only sent to the base URL it was saved with. Changing the
  provider or base URL needs the key again; leaving `api_key` out then means "no
  key" for an OpenAI-compatible server, and is refused for OpenAI.
- An OpenAI-compatible server without a key gets `Authorization: Bearer none`,
  never the server's own `OPENAI_API_KEY` (which the OpenAI SDK would otherwise
  fall back to).
- Base URLs entered by people (`allow_public_base_urls`) must be `https`,
  without user info, query or fragment. Every request to them, redirects
  included, checks that the host resolves to public addresses only
  (`PublicOnlyTransport`). There is still a small window between that check and
  the connection (DNS rebinding); keep `allow_public_base_urls` off if your
  network can't tolerate it.
- If `agents.credentials_key` changes, saved keys can't be decrypted: the
  account API shows `usable: false`, agents treat the person as having no
  provider, and they have to enter the key again.
- Removed when the person removes it, when an admin removes it
  (`DELETE /_fcs/admin/v1/users/{user_id}/llm`, audited), and when the account
  is deactivated.

### Account API

All under `{client_prefix}/_fcs/v1`, with an access token, mounted with the
agent catalogue.

| Method | Path | Does |
|---|---|---|
| GET | `/account/llm` | `{"available", "provider", "options", "usage"}`: whether the server has a credentials key; the caller's provider or `null` (`provider`, `model`, `base_url`, `has_api_key`, `api_key_hint`, `updated_ts`, `usable`); what they may choose (`providers`, `base_urls`, `custom_base_urls`); and agent runs on their provider in the last 30 days (`days`, `runs`, `input_tokens`, `output_tokens`) |
| PUT | `/account/llm` | Body `{"provider": "openai" \| "openai_compatible", "model", "base_url"?, "api_key"?}`. Leave `api_key` out to keep the saved key (same provider and base URL only); `""` for no key (OpenAI-compatible only). Response `{"provider": {...}}` |
| DELETE | `/account/llm` | `{"removed": bool}` |
| POST | `/account/llm/models` | Body `{"provider", "base_url"?, "api_key"?}` (same key rules). Asks the provider for `GET {base_url}/models`, which also checks the key. `{"models": [...]}`, or `400` with the provider's error |

Errors: `400 M_INVALID_PARAM` for a provider, base URL, model or key that isn't
allowed or valid; `400 M_UNKNOWN` when the provider can't be reached or
answers with an error; `403 M_FORBIDDEN` on `PUT` and `/models` without
`agents.credentials_key`.

## Connections to company services

Agent tools often need other systems: GitLab, Jira, Confluence, an artifact
store. With connections, each person connects **their own account** on those
services, and tools act with **the access of the person who asked**. The package
provides the plumbing, not the tools: you write the tools you need.

### Setting up

The operator lists the services in `agents.connections` (every field is in
[configuration.md](configuration.md#agents-agentsettings)), and sets
`agents.credentials_key`, which encrypts the tokens people save:

```bash
export FCS_AGENTS__CREDENTIALS_KEY=...   # openssl rand -base64 32, once
export FCS_AGENTS__CONNECTIONS='[
  {"id": "gitlab", "kind": "gitlab", "base_url": "https://gitlab.corp.example"},
  {"id": "jira", "kind": "jira", "base_url": "https://jira.corp.example"},
  {"id": "wiki", "kind": "confluence", "base_url": "https://confluence.corp.example"},
  {"id": "artifacts", "name": "Artifactory", "base_url": "https://artifactory.corp.example",
   "auth": "header", "header": "X-JFrog-Art-Api", "check_path": "/api/system/ping"}
]'
```

- `kind` is a preset for how the token is sent and checked (below); `custom`
  services set `auth`, `header` and `check_path` themselves. Presets can be
  overridden field by field.
- People never type addresses, so the services may be on private networks.
- Services with certificates from an internal CA take a `ca_bundle` (a PEM
  file). Requests honour `HTTPS_PROXY` and `NO_PROXY`: put internal hosts in
  `NO_PROXY` if the server uses a proxy.

| `kind` | `auth` | `check_path` |
|---|---|---|
| `gitlab` | `bearer` | `/api/v4/user` |
| `jira` | `bearer` | `/rest/api/2/myself` |
| `confluence` | `bearer` | `/rest/api/user/current` |
| `custom` | `bearer` unless set | none unless set |

These suit self-hosted installs with personal access tokens (GitLab, Jira 8.14+
and Confluence 7.9+ Data Center or Server). `auth` is `bearer`
(`Authorization: Bearer <token>`), `header` (`<header>: <token>`) or `basic`
(a user name and the token as the password; people then enter both). Cloud
Atlassian sites take `basic` with the person's email and an API token.

### People connect their accounts

In their settings, people paste a personal access token per service (plus a
user name for `basic` services). The server sends it to `check_path` first: a
200 saves it and shows who it belongs to ("Connected as Alice Anders (alice)",
from `displayName`, `name`, `username`, `emailAddress` or `email` in the answer); a 401 or 403
refuses it. The check waits `agents.test_timeout_seconds` (15). Services without
a `check_path` take the token unchecked.

### Writing tools

The [guide to writing tools for company services](company-tools.md) covers
this in depth (what to return, errors, approvals, testing, corporate
networks), and [`examples/company_tools`](../examples/company_tools) has
working GitLab, Jira and Confluence tools to copy.

```python
from pydantic_ai import RunContext
from fast_chat_server.agents import AgentContext, MatrixAgent

tracker = MatrixAgent(
    localpart="tracker",
    display_name="Tracker",
    model="openai:gpt-5-mini",
    instructions="You help people with their Jira issues.",
    connections=["jira"],  # people must connect Jira before it answers them
)


@tracker.tool
async def my_open_issues(ctx: RunContext[AgentContext[None]]) -> str:
    """List the Jira issues assigned to me."""
    jira = await ctx.deps.connection("jira")  # the asker's own token
    resp = await jira.get(
        "/rest/api/2/search",
        params={"jql": "assignee = currentUser() AND resolution = Unresolved"},
    )
    resp.raise_for_status()
    return "\n".join(f"{i['key']}: {i['fields']['summary']}" for i in resp.json()["issues"])


@tracker.tool(requires_approval=True)
async def comment(ctx: RunContext[AgentContext[None]], key: str, text: str) -> str:
    """Comment on a Jira issue, as me."""
    jira = await ctx.deps.connection("jira")
    resp = await jira.post(f"/rest/api/2/issue/{key}/comment", json={"body": text})
    resp.raise_for_status()
    return "commented"
```

`ctx.deps.connection(id)` returns a `ServiceConnection` for the person who
asked (the original requester, on a run resumed after an approval):

- `get`, `post`, `put`, `patch`, `delete` and `request(method, path, **kwargs)`
  take a path under the service's `base_url` and httpx keyword arguments
  (`params`, `json`, `headers`, ...), and return an `httpx.Response`. Absolute
  URLs are accepted only under `base_url` (for pagination links); anything else
  raises `ValueError`, so the token never goes elsewhere. Redirects aren't
  followed.
- `id`, `name`, `kind`, `base_url`, `account_name` and `username` describe the
  connection. The token itself is never exposed, nor in `repr()`.
- A **401** answer marks the connection `refused` and raises `ConnectionNeeded`:
  the run stops and the person is asked to connect again. Other statuses,
  including 403 (no permission for that resource), are the tool's to handle.
- Requests time out after `agents.connection_timeout_seconds` (30).
- An id that isn't in `agents.connections` raises `LookupError`.

### People who haven't connected

An agent with `connections=[...]` checks them before it runs. Someone without
all of them gets an `m.notice` instead of an answer, a reply to their message
mentioning them, at most once an hour per agent, room and person (like
[providers](#who-pays)); nothing is recorded in `agent_runs`:

```json
{"msgtype": "m.notice",
 "body": "Alice: Tracker works with Jira as you. Connect your account in your settings (Connections) to use it.",
 "m.mentions": {"user_ids": ["@alice:eng.corp.example"]},
 "fcs.agent": {"agent": "@tracker:eng.corp.example", "model": null, "status": "needs_connection",
               "user": "@alice:eng.corp.example", "services": ["jira"], "reason": "missing"}}
```

A tool may also ask for a connection the agent didn't declare. If the person
hasn't connected it (or its token was refused), `connection()` raises
`ConnectionNeeded`; the run ends as `error` (`needs connection <id>
(<reason>)`) and the same notice is sent, every time. Tools can raise
`ConnectionNeeded(service_id, name, reason)` themselves too.

`reason` is `missing`, `refused` (the service answered 401: expired or
revoked), `unreadable` (the credentials key changed) or `remote` (people on
other servers connect their accounts on their own server, not here).

### Approvals act as the requester

A tool that changes something with Alice's token should only run if Alice
agrees. So on agents with `connections`, `approval_by` defaults to
`"requester"`: only the person who asked can approve. Anyone with
`approval_power_level` may still deny. The approval notice says who can
approve, and `fcs.agent.approval_request` carries `approval_by` and
`requester`. Set `approval_by="power_level"` to go back to the usual rule.

### Tokens

- Stored in `user_connections` (migration `0011`), one row per person and
  service, encrypted with XChaCha20-Poly1305 under `agents.credentials_key`,
  bound to the user ID and the service (a row copied to another user or
  service doesn't decrypt).
- Never returned by any API once saved: the account API shows the last four
  characters (tokens of 12 characters or more), the admin API not even those.
  Not in logs, run records, traces or messages.
- Removed when the person removes them, when an admin does
  (`DELETE /_fcs/admin/v1/users/{user_id}/connections/{service_id}`, audited),
  and when the account is deactivated.
- A connection to a service later removed from `agents.connections` stays
  stored but isn't usable (`usable: false`); it is used again if the service
  comes back with the same id.

### Account API

All under `{client_prefix}/_fcs/v1`, with an access token, mounted with the
agent catalogue.

| Method | Path | Does |
|---|---|---|
| GET | `/account/connections` | `{"available", "services": [...]}`: whether connections are configured (and a credentials key set), and each service: `id`, `name`, `kind`, `base_url`, `needs_username`, `checks_token`, `token_url`, and `connection`: the caller's (`service`, `username`, `account_name`, `status`, `usable`, `token_hint`, `created_ts`, `updated_ts`) or `null` |
| PUT | `/account/connections/{id}` | Body `{"token", "username"?}`: checks the token with the service, then saves it. Leave `token` out to check the saved one again (and change the user name). Response `{"connection": {...}}` |
| DELETE | `/account/connections/{id}` | `{"removed": bool}` |

Errors: `404 M_NOT_FOUND` for a service that isn't configured (or without
`agents.credentials_key`); `400
M_INVALID_PARAM` for a missing or malformed token or user name; `400
M_FORBIDDEN` when the service refuses the token; `400 M_UNKNOWN` when it can't
be reached or answers with another error.

## What tools see (`context.py`)

Tools receive `ctx: RunContext[AgentContext[YourDeps]]`. `ctx.deps` is an
`AgentContext` dataclass:

| Field | Contents |
|---|---|
| `server` | The `MatrixServer` (full access; treat it as internal API) |
| `agent` | The `MatrixAgent` |
| `room` | A `RoomHandle` for the room of the run, acting as the agent's user |
| `event` | The triggering event (for a resumed run, the original trigger) |
| `sender` | The user who triggered the run (for a resumed run, the original requester) |
| `run_id` | The `agent_runs.run_id` of this run |
| `app` | What `deps_factory` returned, or `None` |
| `reply_relation` | The `m.relates_to` the answer will use (its thread, or a reply), or `None` |
| `server_name` | Property: the local server name |
| `send_file(data, filename, mimetype=None, caption=None)` | Async: sends a file where the answer goes (see [Sending files](#sending-files)) |
| `send_artifact(content, *, title=None, kind=None, artifact_id=None)` | Async: shares a document, or a new version of one, where the answer goes; returns an `Artifact` (see [Documents](#documents-artifacts)) |
| `connection(service_id)` | Async: the requester's `ServiceConnection` to a company service ([Connections](#connections-to-company-services)) |

On a resumed run (after an approval), the runtime also sets an undeclared
attribute `approved_by` with the user ID that approved or denied.

`RoomHandle` is a narrow API for one room. All writes go through
`server.events.create_event` in a transaction, so they obey the room's auth rules
and power levels for the agent's user.

| Method | Does |
|---|---|
| `send_event(type, content, state_key=None)` | Sends any event; returns the event ID |
| `send_text(body, **extra)` | `m.room.message` with `msgtype: m.text` |
| `send_markdown(body, **extra)` | `m.text` with `body` and, when it has formatting, its HTML rendering as `formatted_body` |
| `send_notice(body, **extra)` | `m.room.message` with `msgtype: m.notice` |
| `send_file(data, filename, *, mimetype=None, caption=None, relates_to=None, **extra)` | Uploads `data` as the agent and sends it as `m.file` (`m.image`, `m.video`, `m.audio` by type); see [Sending files](#sending-files) |
| `send_artifact(content, *, title=None, kind=None, artifact_id=None, relates_to=None, **extra)` | Shares a document (an artifact) or, with `artifact_id`, its next version; returns the `Artifact` sent |
| `artifacts()` | The latest version of each artifact in the room (`Artifact` objects), most recently changed first |
| `artifact(artifact_id)` | The latest version of one artifact, or `None` |
| `read_artifact(artifact_or_id)` | The text of an artifact: the version given, or the latest for an id |
| `artifact_editors(artifact_id)` | Who is editing an artifact right now (`Editor`: `user_id`, `started_ts`, `expires_ts`), the earliest to start first |
| `react(event_id, key)` | `m.reaction` annotation |
| `state(type, state_key="")` | Content of a current state event, or `None` |
| `members()` | Sorted user IDs with `membership: join` |
| `history(limit=20)` | Recent events in client format, oldest first. Includes every event type and does not filter redacted, rejected or soft-failed events |

### Sending files

Tools can send documents, exports and images people download from the chat:

```python
@agent.tool
async def export_tickets(ctx: RunContext[AgentContext[None]]) -> str:
    """Send the open tickets as a CSV file."""
    csv = "ticket,title\n" + "\n".join(f"{t.id},{t.title}" for t in await open_tickets())
    await ctx.deps.send_file(csv, "tickets.csv", caption="Open tickets")
    return "Sent tickets.csv."
```

- `ctx.deps.send_file` sends it **where the answer goes**: in the same thread, or
  as a reply, so it shows up next to the agent's answer (sent before it). It
  carries `fcs.agent` with `status: "file"` and the `run_id`.
  `ctx.deps.room.send_file` sends to the room's main timeline unless given
  `relates_to`.
- `data` is `bytes`, or `str` (sent as UTF-8). The content type comes from the
  file name unless `mimetype` is given (`.md`, `.csv`, `.txt`, `.json` are known
  everywhere; text gets `charset=utf-8`).
- The message is a standard Matrix file message, so every client shows a
  download, and the file federates like any upload:

  ```json
  {"msgtype": "m.file", "body": "Open tickets", "filename": "tickets.csv",
   "url": "mxc://eng.corp.example/AbC...", "info": {"mimetype": "text/csv; charset=utf-8", "size": 79}}
  ```

  `body` is the caption, or the file name without one. Images get `m.image`
  and, for PNG and GIF, their width and height (`info.w`, `info.h`).
- The upload is the agent user's: it counts against `media.max_upload_bytes` and
  `media.max_bytes_per_user`, and raises `MatrixError` (413) past them, which
  ends the run with an error. Catch it to tell the model instead.

### Documents (artifacts)

Agents can write documents (Markdown, plain text or CSV) that people open,
download and edit, and that the agent works on again later. Each is an
**artifact**: a file message with an `fcs.artifact` field, sent again with the
next version number each time it changes.

```python
writer = MatrixAgent(localpart="writer", model=..., artifacts=True)
```

With `artifacts=True`, each run gets three tools (listed in the catalogue like
the agent's own) and more instructions:

| Tool | Does |
|---|---|
| `create_document(title, content, kind="markdown")` | Shares a new document where the answer goes; `kind` is `markdown`, `text` or `csv` |
| `update_document(document_id, content, title=None)` | Shares the next version (the whole new text); refused while someone is editing the document |
| `read_document(document_id)` | The text of the latest version |

The instructions tell the model to put documents, reports and tables in
documents rather than in its message, and list the room's documents (latest
versions, with who changed them last). The text of each is included up to
30,000 characters in all, documents the conversation shared first, then the most
recently changed; the others are listed for `read_document`. So when someone
saves a new version, the next answer works from it. In the message history, a
shared document appears as `[shared document "Release notes" (markdown, id
1f2e3d4c5b6a, version 2)]`. Errors (an unknown id, an upload past the limits)
go back to the model as the tool's result.

Tools can do the same without `artifacts=True`:

```python
@agent.tool
async def write_report(ctx: RunContext[AgentContext[None]]) -> str:
    """Write the weekly report."""
    report = await ctx.deps.send_artifact(await build_report(), title="Weekly report")
    return f"Shared {report.describe()}."   # 'document "Weekly report" (markdown, id ..., version 1)'
```

`ctx.deps.send_artifact(content, title=..., kind="markdown")` creates one;
`ctx.deps.send_artifact(content, artifact_id=...)` sends the next version
(keeping the title and kind unless given). It raises `LookupError` for an id the
room doesn't have, `ValueError` for a missing title or unknown kind, and
`MatrixError` (413) past the upload limits. `ctx.deps.room.artifacts()`,
`artifact(id)` and `read_artifact(...)` read them.

**The event format.** One version is an ordinary file message, so clients that
don't know artifacts show a download, and it federates like any file:

```json
{
  "msgtype": "m.file",
  "body": "Release notes (version 2)",
  "filename": "release-notes.md",
  "url": "mxc://eng.corp.example/AbC...",
  "info": {"mimetype": "text/markdown; charset=utf-8", "size": 1234},
  "fcs.artifact": {"id": "1f2e3d4c5b6a", "kind": "markdown", "title": "Release notes", "version": 2}
}
```

- `id`: 1 to 64 of `A-Z a-z 0-9 _ -`, the same for every version.
- `kind`: `markdown`, `text` or `csv`; `title`: the document's title;
  `version`: 1, 2, ... `body` is the title, with "(version N)" from version 2.
- Anyone in the room may send a new version (a person editing it in a client
  sends the same content with the next `version`). The latest version is the
  newest such message for the `id` in the room; redacted ones don't count.
  Messages with a malformed `fcs.artifact` are ordinary files.
- A new version never triggers an agent (even in a direct chat, or when its
  title names the agent): saving an edit isn't a request. The agent sees it in
  its history and instructions the next time it's asked.
- Versions the agent sends go where its answer goes and carry `fcs.agent`
  (`status: "file"`).

**Editing.** People edit one at a time. Someone editing a document says so with
`fcs.artifact.editing` events (clients don't show them; agents aren't triggered
by them), renewed every few minutes while they edit:

```json
{"id": "1f2e3d4c5b6a", "editing": true, "started_ts": 1700000000000, "expires_ts": 1700000600000}
```

and `"editing": false` when they save or stop. A session is active while the
newest of that person's events for the `id` says `editing` and hasn't expired
(an event counts for at most 15 minutes after it was sent, whatever
`expires_ts` says). Clients let the earliest `started_ts` edit and show the
others who is editing. It is advisory, not enforced by the server:

- `update_document` refuses while anyone is editing the document, and the
  model's instructions mark it "being edited by ... right now".
- `ctx.deps.room.artifact_editors(id)` tells tools who is editing.
- A client saving an edit sends the next version where the latest one is (its
  thread, if it's in one). If a version was saved since the person started, the
  web client warns them first ("saved version N while you were editing").

## History (`history.py` and `AgentRuntime._history`)

Before a run, the runtime loads `m.room.message` events up to and including the
trigger (only visible events, via `visible_event()`), newest first, at most
`history_limit * 4` rows. It then keeps either the thread the reply goes to (the
root plus events whose `m.relates_to.rel_type` is `m.thread` with that root) or
only main-timeline messages, and finally the last `history_limit` of those. In
busy rooms with many threads, the 4x over-fetch can leave fewer than
`history_limit` messages.

`to_model_messages(events, agent_user_id, names)` converts them:

- Messages from anyone other than the agent become `UserPromptPart`s with the text
  `"<display name>: <body>"`. Display names come from `m.room.member` state
  (falling back to the user ID).
- The agent's own messages become `TextPart`s in a `ModelResponse`.
- Consecutive messages from the same side are merged, so requests and responses
  alternate. Leading responses are dropped, since a conversation must start with
  a request.
- Only events of type `m.room.message` with a non-empty string `body` are used.
  Artifacts become `[shared document "<title>" (<kind>, id <id>, version <n>)]`.

For a command trigger, the last message is rebuilt with the prefix removed. When
the triggering event is not a message (an `on.event` trigger for another event
type), or the history is empty, the runtime adds a prompt `"Event received:
{...}"` with the event's `type`, `sender`, `state_key` and `content` as JSON. It
is added even when the history already ends with an unanswered message, so the
model always sees the event that started the run.

Each run also gets per-run instructions: the agent's display name and user ID,
the room name (from `m.room.name`, if set), who it is answering, and "Reply with
the message text only.", plus, for `artifacts=True` agents, the room's documents
([Documents](#documents-artifacts)).

## The runtime (`runtime.py`)

### Provisioning

On startup (the hook registered with `server.on_startup`), each registered agent
is provisioned with `server.auth.ensure_local_user(..., user_type="agent")`; the
runtime then sets `user_type`, `display_name` and, if given, `avatar_url` on the
`User` row. Only after that does the runtime start reacting to events.

### Dispatch

`server.add_event_listener()` calls the runtime for every event **this process**
persists after its transaction commits: local events and accepted events
received over federation (`persist_federated`). Backfilled events are not passed
to listeners. Each event is handled in its own `asyncio` task (`_dispatch`);
exceptions are logged and swallowed.

For each event:

1. **Invites.** An `m.room.member` event whose `state_key` is an agent: if the
   membership is `invite`, `auto_join` is on, the room is allowed and the sender
   is trusted, the agent joins with `server.rooms.join`. Nothing else happens for
   that event.
2. Events sent by any registered agent are ignored, so agents never answer each
   other or themselves.
3. **Approvals.** Reactions, and messages with an `m.in_reply_to` target, are
   checked against pending approvals first (see below). A thread message whose
   relation has `is_falling_back: true` is not a reply: its `m.in_reply_to` is
   only the fallback for clients without threads.
4. A new version of a document ([Documents](#documents-artifacts)) is ignored.
5. **Triggers.** For each agent that is joined to the room, allowed in it, and
   trusts the sender, the first matching trigger starts a run, unless the agent
   is rate-limited in that room.

### Remote users

`_sender_trusted()` accepts a sender whose server name is the local server, or
any sender when the agent has `trust_remote_users=True`. This applies to invites
to triggers and to approvals: without `trust_remote_users`, a remote user's
approval or denial is ignored whatever their power level.

### Rate limiting

`_rate_ok()` keeps a sliding 60-second window of run start times per
`(agent, room)` in memory. When the window holds `max_runs_per_minute` entries,
the trigger is dropped with a warning log; it is not queued. Approvals are not
rate-limited.

### Serialization and concurrency

`_run_serialized()` takes an `asyncio.Lock` per `(agent user ID, room ID)` and
then a process-wide `asyncio.Semaphore` (`MAX_CONCURRENCY = 8`, configurable only
through `AgentRuntime(server, max_concurrency=...)`, which `MatrixServer.agents`
does not expose). Runs of one agent in one room therefore happen one at a time;
different rooms and agents run in parallel up to the cap. While a job holds its
room lock and waits for the semaphore, other jobs for that room wait too.

Within one dispatch task, matching agents run one after another.

### Reply modes

`_reply_relation()` decides how the answer relates to the trigger:

| Mode | Result |
|---|---|
| `thread` | `m.thread` relation (with `is_falling_back` and `m.in_reply_to` the trigger). The root is the trigger's thread root, or the trigger itself |
| `reply` | `m.in_reply_to` the trigger; history still follows the trigger's thread if it has one |
| `message` | A plain message, unless the trigger is in a thread: then it answers in that thread |
| `auto` | `message` when the room has at most 2 joined members and the trigger is not in a thread; `thread` otherwise |

While the model runs, the agent shows a typing notification (60 s timeout),
cleared in a `finally` block.

### Run records (`AgentRun`)

Each run inserts a row in `agent_runs` (`storage/models.py`) with status
`running`, then `_finish_run()` updates it.

| Column | Meaning |
|---|---|
| `run_id` | `secrets.token_hex(8)` |
| `agent_user_id`, `room_id`, `trigger_event_id`, `requester` | What started it |
| `status` | `running`, `done`, `awaiting_approval` or `error` |
| `model` | `MatrixAgent.model_name` at start, or the requester's model |
| `paid_by` | `server` (the agent's own model) or `user` (the requester's provider) |
| `input_tokens`, `output_tokens`, `requests`, `tool_calls` | From Pydantic AI usage, added up across the original and resumed parts of a run |
| `active_ms` | Time spent running, added up across the parts of a run; the wait for an approval is not included |
| `error` | `repr()` of the exception, `"cancelled"`, `"interrupted"`, `"could not send the approval request"`, `"no provider"` or `"needs connection <id> (<reason>)"` |
| `created_ts`, `finished_ts` | Milliseconds |

On failure, the agent sends an `m.notice` "Sorry, something went wrong while
answering." and records `status="error"`. If a run is cancelled (shutdown), it is
recorded as `error`/`cancelled` and no notice is sent. At startup, runs still
`running` that started more than 30 minutes ago (`STALE_RUN_MS`) were left by a
process that crashed or was killed; they are marked `error`/`interrupted`.
Younger ones may belong to another live worker and are left alone. There is no
admin API for runs yet; query the table directly.

### The `fcs.agent` content field

Every message the runtime sends (`_send`) carries:

```json
"fcs.agent": {"agent": "@helpdesk:eng.corp.example", "model": "...", "run_id": "...", "status": "done"}
```

`status` is `done`, `awaiting_approval`, `error`, `needs_provider` (see
[People's own providers](#peoples-own-providers)) or `needs_connection` (see
[Connections](#connections-to-company-services)). `model` is the model that
answered: the requester's own for agents on people's providers. Final answers use
`msgtype: m.text`; error notices and approval requests use `m.notice`. Messages a
tool sends through `RoomHandle` do not carry this field unless the tool adds it.

### Formatted answers

Models answer in Markdown. An answer keeps it as `body` (the plain-text
fallback, and what agents read back in their history) and, when it has any
formatting (emphasis, lists, headings, tables, code, links), adds the HTML
rendering as Matrix clients expect it:

```json
{"msgtype": "m.text",
 "body": "**2 open:**\n\n| Ticket | Title |\n|---|---|\n| #101 | Printer jammed |",
 "format": "org.matrix.custom.html",
 "formatted_body": "<p><strong>2 open:</strong></p>\n<table>...</table>"}
```

- CommonMark with tables and strikethrough, rendered by `markdown-it-py` (part of
  the `agents` extra), with single line breaks kept.
- Raw HTML in the model's text is escaped, never passed through, and links keep
  only safe schemes (no `javascript:`). Clients must still sanitize
  `formatted_body` like any message's: the example client does.
- Text without formatting gets no `formatted_body`.
- `MatrixAgent(markdown=False)` sends plain `body` only. Tools can send Markdown
  with `ctx.deps.room.send_markdown(text)`.

### Approvals

A tool registered with `requires_approval=True` makes Pydantic AI return
`DeferredToolRequests` (the runtime runs with `output_type=[str,
DeferredToolRequests]`). The runtime then:

1. Sends an `m.notice` listing the calls, e.g. `• close_ticket(ticket_id=42)`,
   with "React with ✅ to approve or ❌ to deny (needs power level N)". The event
   also carries `fcs.agent.approval_request` with `run_id`, `status`, `tools`
   (`tool_call_id`, `tool_name`, `args`), `approve_key`, `deny_key`,
   `min_power_level`, `approval_by` and `requester`, so custom clients can
   render buttons. With `approval_by: "requester"` the text says only the
   requester can approve.
2. Stores an `AgentPendingApproval` row keyed by the notice's event ID, with the
   serialized message history and the pending calls. It survives restarts. If
   the notice could not be sent, nothing is stored and the run ends as `error`
   ("could not send the approval request"): nobody could approve it.
3. Finishes the run record as `awaiting_approval`.

A decision is either an `m.reaction` on the notice or a message whose
`m.in_reply_to` points at it. Accepted keys (reaction keys as-is; reply bodies
stripped and lower-cased):

- approve: `✅`, `✔️`, `👍`, `approve`, `approved`, `yes`
- deny: `❌`, `✖️`, `👎`, `deny`, `denied`, `no`

Anything else falls through to normal trigger handling. With
`approval_by="power_level"` (the default for agents without connections), the
decider must have a power level of at least `approval_power_level` in the room,
and the original requester may always **deny**. With `"requester"`, only the
requester may approve; others with the power level may still deny. Unauthorized decisions are logged and ignored (the
event is consumed, so it does not trigger the agent either). The pending row is
deleted and the delete's row count checked, so only one decision wins, even
across workers sharing the database.

The run then resumes under the same `run_id` with `DeferredToolResults`: all
calls approved, or all denied with `ToolDenied("The tool call was denied by
<user>.")`. There is no per-call decision. The answer is sent as a reply to the
approval notice (in the thread, if the run was in one). The resumed part gets the
same per-run instructions as the first. A resumed run can ask for approval
again. If it is cancelled (shutdown) before it finishes, the pending approval is
stored again and the run goes back to `awaiting_approval`, so it can be decided
after the restart.

Many clients set `m.in_reply_to` on thread messages as a fallback pointing at the
latest thread event. Such messages (`is_falling_back: true`) are not treated as
replies, so a plain "yes" typed in the thread does not approve anything; react,
or reply to the notice explicitly.

## Agent catalogue (`api.py`)

`GET {client_prefix}/_fcs/v1/agents` (for example `/chat/_fcs/v1/agents`) needs an
access token. It is mounted in the `_fcs/v1` sub-app via `add_fcs_router()` and
returns:

```json
{"agents": [{"user_id": "...", "display_name": "...", "description": "...",
  "avatar_url": null, "model": "...", "credentials": "server",
  "triggers": ["mention", "command !ticket"],
  "commands": ["!ticket"], "tools": [{"name": "...", "description": "...",
  "requires_approval": false}], "reply_mode": "auto",
  "connections": [{"id": "jira", "name": "Jira", "connected": false}],
  "approval_by": "requester"}],
 "provider_configured": false}
```

`credentials` is `"user"` for agents that run on the caller's own provider
(their `model` is then `null`), and `provider_configured` whether the caller has
a provider those agents can use. `connections` lists the services the agent
needs and whether the caller has a usable connection to each.

## Observability

- **Metrics**, in `_finish_run()`: `fcs_agent_runs_total{agent, status}` once
  per run, with its final status (`done` or `error`);
  `fcs_agent_approval_requests_total{agent}` each time a run pauses for approval;
  `fcs_agent_run_duration_seconds{agent}` once per finished run, from the run's
  `active_ms` (time spent running, not waiting for a human); and
  `fcs_agent_tokens_total{agent, kind}` with `kind` `input` or `output`. See
  `docs/observability.md`.
- **Tracing**: each `agent.run(...)` gets
  `capabilities=server.tracing.agent_capabilities()`, a Pydantic AI
  `Instrumentation` capability using the server's tracer provider, or nothing
  when tracing is off. Prompts and replies are included only with
  `tracing.agent_content=true`. Runs also pass
  `metadata={"fcs.run_id": ..., "matrix.room_id": ...}` to Pydantic AI.
- **Logs**: logger `fast_chat_server.agents.runtime` (dispatch failures, rate
  limiting, failed sends, refused approvals).

## Example

```python
from fastapi import FastAPI
from pydantic_ai import RunContext

from fast_chat_server import MatrixServer, Settings
from fast_chat_server.agents import AgentContext, MatrixAgent, on

app = FastAPI()
matrix = MatrixServer(Settings(server_name="eng.corp.example"))

ops = MatrixAgent(
    localpart="ops",  # @ops:eng.corp.example
    display_name="Ops",
    description="Restarts services on request.",
    model="anthropic:claude-sonnet-5-5",
    instructions="You operate the team's services. Be brief.",
    triggers=[on.mention(), on.direct_message(), on.command("!ops")],
    approval_power_level=100,
)


@ops.tool(requires_approval=True)
async def restart_service(ctx: RunContext[AgentContext[None]], name: str) -> str:
    """Restart a service."""
    await ctx.deps.room.send_notice(f"Restarting {name} (asked by {ctx.deps.sender})")
    return f"{name} restarted"


matrix.agents.register(ops)    # before the app starts
matrix.install(app, client_prefix="/chat")
```

Testing it without an LLM, as in `tests/integration/test_agents.py`:

```python
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from fast_chat_server.agents import MatrixAgent
from fast_chat_server.testing.harness import TestHomeserver

async def test_echo(database_url: str) -> None:
    bot = MatrixAgent(
        localpart="helper",
        model=FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart("on it")])),
    )
    async with TestHomeserver(database_url=database_url, agents=[bot]) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[bot.user_id], is_direct=True)
        await hs.agents_idle()            # the agent joins
        await alice.send(dm, "hi")
        await hs.agents_idle()            # the run finishes
        events = await alice.messages(dm)
        reply = [e for e in events if e["sender"] == bot.user_id and e["type"] == "m.room.message"][-1]
        assert reply["content"]["fcs.agent"]["status"] == "done"
```

## Waiting and shutdown

`wait_idle(timeout=10.0)` waits until every task the runtime spawned (dispatch,
provisioning) has finished, raising `TimeoutError("agents still busy")` past the
deadline. `TestHomeserver.agents_idle()` wraps it. It is meant for tests.

On shutdown, the runtime stops accepting events and cancels all its tasks, then
waits for them. In-flight `_run` jobs record `error`/`cancelled`; resumed runs
put their approval back (see Approvals).

## Limitations

- **Per-process work.** Listeners, locks, the semaphore and the rate-limit
  windows are in memory. A job runs in the process that persisted the triggering
  event, so with several workers, per-(agent, room) ordering and rate limits hold
  per worker only. Only the approval claim is coordinated through the database.
  No queue on the bus is used (PLAN 7.3 describes one).
- **Ordering within a process** is best effort: each event gets its own task,
  and the task reads room state from the database before reaching the lock.
- **Lost work.** A run interrupted by a crash is not retried: it is marked
  `error`/`interrupted` at the next startup (after 30 minutes), and nobody is
  told in the room.
- **Approval feedback.** Unauthorized decisions get no reply. The notice text
  mentions only reactions, though replies work too.
- **People's own providers** speak the OpenAI Chat Completions API only (OpenAI
  and compatible servers). There are no per-person budgets or limits beyond
  the agent's `usage_limits` and `max_runs_per_minute`, and people on other
  servers can't use agents that run on people's providers.
- **Connections** take pasted tokens only (no OAuth "Connect" buttons), one
  token per person and service. Approvals are all-or-nothing per run, so a run
  that asks for several tool calls is approved or denied as a whole by the
  requester.
- **Documents** (artifacts): editing one person at a time is advisory: the
  server doesn't stop someone sending a version while another person edits
  (clients don't let them start, and warn before saving over a newer version).
  Only the newest 5,000 artifact messages of a room are searched for latest
  versions, and the newest 500 editing events of the last 15 minutes for editors.
- Not built yet (PLAN section 7): streaming replies with `m.replace` edits (the
  `streaming` status), `on.history(...)` options, built-in toolsets, an admin
  view of runs, per-agent budgets beyond `usage_limits`, and handling of
  encrypted rooms.
- The runtime does a current-state read for every persisted event while any
  agent is registered, whether or not an agent is in the room.

## Tests

`tests/integration/test_agents.py` runs agents end to end with Pydantic AI's
`FunctionModel` and `TestHomeserver(agents=[...])`:

| Test | Covers |
|---|---|
| `test_mention_in_group_room_replies_in_thread` | Auto-join, mention trigger, thread replies, thread history, `fcs.agent` |
| `test_direct_message_history_and_command` | DM trigger, alternating history, command prefix stripping |
| `test_tools_get_context_and_app_deps` | `AgentContext`, `deps_factory`, the catalogue endpoint |
| `test_tool_approval_by_reaction` | Approval notice, power level check, single claim |
| `test_requester_can_deny` | Deny by reply from the requester |
| `test_failures_are_reported_and_recorded` | Error notice and `AgentRun` error record |
| `test_allowed_rooms_and_agent_profile` | `allowed_rooms`, profile provisioning |
| `test_answers_carry_their_markdown_as_html` | `formatted_body` for answers with formatting, escaped raw HTML |
| `test_markdown_can_be_turned_off` | `markdown=False` |
| `test_tools_send_files_next_to_the_answer` | `send_file`: thread, content types, image sizes, downloads, upload limits |
| `test_agents_leave_documents_alone_while_someone_edits` | Editing sessions: who edits (earliest first, expiry, stopping), `update_document` refused, the instructions' mark |
| `test_agents_write_documents_and_work_from_the_latest_version` | `artifacts=True`: the document tools, a person's new version in the instructions, history lines, tool errors, redacted versions |

`tests/integration/test_agents_fixes.py` covers the runtime fixes:

| Test | Covers |
|---|---|
| `test_event_trigger_is_shown_after_an_unanswered_message` | The "Event received" prompt for `on.event` triggers |
| `test_unsent_approval_request_fails_the_run` | No stored approval when the notice can't be sent |
| `test_resumed_run_cancelled_at_shutdown_can_be_approved_again` | Approval restored on shutdown |
| `test_interrupted_runs_are_failed_at_startup` | `error`/`interrupted` for stale `running` rows |
| `test_resumed_run_keeps_its_instructions` | Per-run instructions on resume |
| `test_remote_users_cannot_approve` | Remote approvals need `trust_remote_users` |
| `test_plain_thread_message_is_not_an_approval` | `is_falling_back` thread messages |
| `test_approval_runs_are_counted_once_without_the_wait` | Run counter, approval counter, `active_ms` |

`tests/integration/test_agent_providers.py` covers people's own providers,
against a fake OpenAI-compatible server (`LlmProviderService.route_to_app`):

| Test | Covers |
|---|---|
| `test_agents_need_the_askers_own_provider` | The hourly `needs_provider` notice, the account API, listing models, the key kept out of responses and stored encrypted, the answer on the person's model and key, `paid_by`, usage |
| `test_each_person_pays_for_their_own_questions` | Two people, two providers; `Bearer none` without a key |
| `test_server_paid_agents` | `credentials="server"` next to agents on people's providers |
| `test_user_agents_need_a_credentials_key` | Settings validation, startup checks |
| `test_a_saved_key_stays_with_its_base_url` | Keeping a key, never sending it to another base URL, allowed base URLs, provider errors |
| `test_public_base_urls` | `allow_public_base_urls`: https only, IP literals, public-address check on each request |
| `test_approved_runs_stay_on_the_askers_provider` | Approvals resume on the requester's provider; a removed provider ends the run |
| `test_admin_and_deactivation` | Admin counts, details, removal, audit, deactivation |
| `test_a_changed_credentials_key` | Unreadable keys after a key change; no credentials key |

`tests/integration/test_agent_connections.py` covers connections, against fake
services (`ConnectionsService.route_to_app`):

| Test | Covers |
|---|---|
| `test_connecting_an_account` | The account API, token checks and refusals, "Connected as", bearer, header and basic auth, unchecked services, tokens kept out of responses and stored encrypted |
| `test_tools_act_as_the_person_who_asked` | The hourly `needs_connection` notice, the catalogue, each person's requests with their own token, 403s left to tools |
| `test_a_refused_token_asks_to_reconnect` | A 401 marks the connection refused, the run's error, the gate until reconnecting |
| `test_connections_the_agent_did_not_declare` | `ConnectionNeeded` from a tool, basic auth |
| `test_only_the_requester_approves_tools_acting_as_them` | `approval_by="requester"`, denials by others, a connection removed before approval |
| `test_admins_and_deactivation` | Admin counts, details, removal, audit, deactivation |
| `test_configuration` | Settings validation, unknown services at startup, `ca_bundle`, `approval_by` defaults |
| `test_service_connection_stays_under_its_base_url` | URLs outside the service refused, `repr`, `ConnectionNeeded` reasons |

These modules are skipped when `pydantic_ai` is not installed.
`tests/integration/test_observability.py::test_agent_metrics_and_spans` checks
the agent metrics and that message content stays out of spans by default; it
is skipped without `pydantic_ai` too.
