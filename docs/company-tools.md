# Writing tools for company services

Agents become useful when they can look things up and get things done in the
systems a team already uses: GitLab, Jira, Confluence, an artifact store, an
internal API. This page is for the developer writing those tools. It builds on
[connections](agents.md#connections-to-company-services), which give each tool
an HTTP client carrying **the token of the person who asked**, so the agent
can do exactly what that person can do, and no more.

The package doesn't ship service tools: every team needs different ones, and
they're short to write. [`examples/company_tools`](../examples/company_tools)
has a working set for self-hosted GitLab, Jira and Confluence to copy and
change.

## The pieces

| Who | Does what | Where |
|---|---|---|
| Operator | Lists the services: an `id`, a `kind`, the `base_url` | `FCS_AGENTS__CONNECTIONS` ([configuration.md](configuration.md#agents-agentsettings)) |
| Each person | Pastes a personal access token once, in their profile | web client: *Profile > Connections* |
| You | Write tools that call `await ctx.deps.connection("<id>")` | your app file |

A tool never sees a token. It gets a `ServiceConnection`, an HTTP client bound
to one service and one person:

```python
from typing import Any

from pydantic_ai import FunctionToolset, RunContext

from fast_chat_server.agents import AgentContext

jira_tools: FunctionToolset[AgentContext[Any]] = FunctionToolset()


@jira_tools.tool
async def jira_issue(ctx: RunContext[AgentContext[Any]], key: str) -> str:
    """Read a Jira issue: its summary and status.

    Args:
        key: the issue key, such as "OPS-7".
    """
    jira = await ctx.deps.connection("jira")  # the asker's Jira, with their token
    resp = await jira.get(f"/rest/api/2/issue/{key}", params={"fields": "summary,status"})
    if resp.status_code == 404:
        return f"There's no issue {key}, or you can't see it."
    resp.raise_for_status()
    fields = resp.json()["fields"]
    return f"{key}: {fields['summary']} [{fields['status']['name']}]"
```

Give the toolset to an agent with `toolsets=[jira_tools]` (any extra keyword
argument of `MatrixAgent` goes to the Pydantic AI `Agent`), or write the same
function with `@agent.tool` on one agent.

## Choosing what the agent needs

**Declare the services** an agent can't do without, with
`MatrixAgent(connections=["jira"])`. People who haven't connected one get a
notice with a **Connect** button before the agent does anything, and the
direct chat shows a banner instead of the message box. Approvals then default
to the requester (below).

**Or let tools ask** when they need a service. An assistant with GitLab, Jira
and Confluence tools shouldn't make someone who only uses Jira connect all
three: leave `connections` out, and `ctx.deps.connection("gitlab")` raises
`ConnectionNeeded` the first time a GitLab tool runs for someone who hasn't
connected it. The run stops and they get the same notice. The example
assistant works this way. Set `approval_by="requester"` yourself then.

## Approvals

Mark every tool that **changes** something with `requires_approval=True`:
comments, new issues, pages, merges, transitions. The agent then posts what it
wants to run, with its arguments, and waits for a ✅ or ❌.

With connections, a change is made **as the person who asked**, so only they
should approve it. That's the default on agents with `connections=[...]`
(`approval_by="requester"`); others with `approval_power_level` can still deny. On agents that
ask for connections from their tools, set it yourself:

```python
assistant = MatrixAgent(..., toolsets=[...], approval_by="requester")
```

Read-only tools don't need approval. Remember what they return is posted in
the room, in front of everyone there: a tool that reads a private issue for
Alice shows it to the whole room. Use direct chats for anything sensitive, or
restrict an agent to some rooms with `allowed_rooms`.

## What to return

Everything a tool returns goes into the model's context, so return **what the
model needs and nothing more**: a few fields per item, not the service's whole
JSON.

- **Short lines**, one per item: key, title, status, a link. Ask the service for
  fewer fields (`fields=` on Jira, `per_page=` on GitLab).
- **Limit lists** (20 items is plenty) and say when there are more: the model
  can narrow the query.
- **Cut long text** (descriptions, pages) to a few thousand characters.
- **Links**, so people can open what the agent found: GitLab returns
  `web_url`; Jira issues are at `{base_url}/browse/{key}`; Confluence returns a
  relative `_links.webui`.
- **Plain text**: strip HTML (Confluence's storage format) before returning
  it.
- **Exports go in a file**, not the context: for "all issues of the sprint as a
  spreadsheet", build the CSV in the tool, send it with
  `await ctx.deps.send_file(csv, "sprint.csv")`, and return a one-line summary
  ([Sending files](agents.md#sending-files)).

## When the service says no

| Answer | What happens | What the tool should do |
|---|---|---|
| 401 | The connection raises `ConnectionNeeded`: the token is marked refused, the run stops, and the person is asked to connect again | Nothing: let it propagate |
| 403 | Returned to the tool | Tell the model the person doesn't have permission |
| 404 | Returned to the tool | Tell the model it doesn't exist (or they can't see it: services often answer 404 for both) |
| 400, 409, 422 | Returned to the tool | Pass the service's message on: it's usually about the arguments, and the model can try again |
| 5xx | Returned to the tool | Say the service is unavailable |
| Timeout, network error | An `httpx.HTTPError` is raised, which ends the run with an error | Catch it if you want a friendlier answer |

Returning a sentence beats raising: the model tells the person what went
wrong, and can try something else. An exception other than
`ConnectionNeeded` ends the run with an error. Raise Pydantic AI's
`ModelRetry("...")` to make the model call the tool again with better
arguments (for example a malformed JQL query).

The example's `problem()` helper turns any failed response into such a
sentence.

## Calling the service

`ServiceConnection` has `get`, `post`, `put`, `patch`, `delete` and
`request(method, path, ...)`. They take a path under the service's `base_url`
and the usual [httpx](https://www.python-httpx.org/) keyword arguments, and
return an `httpx.Response`.

- **Paths**, not URLs: `"/rest/api/2/search"`. Absolute URLs work only under
  the service's `base_url` (pagination links); anything else raises
  `ValueError`, so a token can't be sent elsewhere.
- **Encode what goes in a path**: `quote(project, safe="")` turns a GitLab
  project path `platform/api` into one segment (`platform%2Fapi`). Pass query
  values in `params=`, which encodes them for you.
- **Escape what goes in a query language**: quotes in Confluence CQL or Jira
  JQL strings (`text ~ "..."`) need a backslash.
- **Who's asking:** `conn.account_name` (from the token check) and
  `conn.username` (for basic auth). GitLab filters some lists by user name:
  ask `/api/v4/user` (see the example's `gitlab_my_merge_requests`).
- Redirects aren't followed, and requests time out after
  `agents.connection_timeout_seconds` (30).

## Testing your tools

Point the connections at a fake service, an ASGI app, with
`server.connections.route_to_app(app)` (or `route_to_app(app, "jira")` for
one service). Nothing leaves the process, and the fake sees the exact
requests:

```python
import base64

from fastapi import FastAPI, Request
from pydantic_ai.models.function import FunctionModel

from fast_chat_server.agents import MatrixAgent
from fast_chat_server.testing.harness import TestHomeserver

KEY = base64.b64encode(b"k" * 32).decode()  # a credentials key for tests

fake = FastAPI()


@fake.get("/rest/api/2/myself")
async def myself(request: Request):
    return {"name": "alice", "displayName": "Alice Anders"}


async def test_my_tools(database_url: str) -> None:
    agent = MatrixAgent(localpart="assistant", model=FunctionModel(...), toolsets=[jira_tools])
    settings = {
        "credentials_key": KEY,
        "connections": [{"id": "jira", "kind": "jira", "base_url": "https://jira.test"}],
    }
    async with TestHomeserver(database_url=database_url, agents=[agent], agent_settings=settings) as hs:
        hs.server.connections.route_to_app(fake)
        alice = await hs.login("alice")
        await alice.put("/chat/_fcs/v1/account/connections/jira", {"token": "alice-token"})
        ...
```

A Pydantic AI `FunctionModel` plays the model: it calls the tool you name with
the arguments you give. [`tests/integration/test_example_company_tools.py`](../tests/integration/test_example_company_tools.py)
tests the example tools this way, approvals and errors included.

## On a corporate network

- **Internal certificates.** If the service's certificate comes from your
  company's own certificate authority, the server rejects it
  (`CERTIFICATE_VERIFY_FAILED`). Give the service a `ca_bundle`: the path to the
  company's CA certificate (PEM), as your IT department provides it.
- **Proxies.** Requests honour `HTTPS_PROXY` and `NO_PROXY`. If the server needs
  a proxy for the internet but the services are internal, list them in
  `NO_PROXY` (`NO_PROXY=.corp.example,localhost`), or the proxy may refuse
  them.
- **Can the server reach it?** Check from the machine the chat server runs on,
  with a token:
  `curl -H "Authorization: Bearer <token>" https://jira.corp.example/rest/api/2/myself`.
  A browser on your laptop may reach things the server can't (VPN, firewall).
- **Context paths.** Some installs live under a path: Confluence at
  `https://wiki.corp.example/confluence`. Put the path in `base_url`; tools'
  paths are relative to it.
- **Tokens expire.** Personal access tokens on GitLab, Jira and Confluence have
  an expiry date (often set by policy). When one expires, the service answers
  401, the connection is marked refused, and the person is asked to connect
  again with a new token. Nothing else is needed.
- **The narrowest token that works.** GitLab tokens have scopes: `read_api` for
  tools that only read, `api` to write. Jira and Confluence tokens carry the
  person's whole access. Tell people which to create (the `token_url` setting
  links them to the page).
- **Rate limits.** Some installs limit requests per user. Keep tools to a few
  requests each; a 429 answer is worth turning into "try again in a minute".

## Creating tokens

Set `token_url` on each service to link people to the right page. On recent
self-hosted versions:

| Service | Page (under `base_url`) | Notes |
|---|---|---|
| GitLab | `/-/user_settings/personal_access_tokens` (`/-/profile/personal_access_tokens` on older versions) | Scopes: `read_api`, or `api` for tools that write |
| Jira (8.14+) | `/secure/ViewProfile.jspa`, then *Personal Access Tokens* | |
| Confluence (7.9+) | `/plugins/personalaccesstokens/usertokens.action` | |

For **Atlassian Cloud**, people create an API token at
`https://id.atlassian.com/manage-profile/security/api-tokens`; the service
takes `"auth": "basic"` (people enter their email as the user name),
Confluence's `base_url` ends in `/wiki`, and some Cloud REST APIs differ from
the self-hosted ones the examples use (Jira Cloud searches with
`/rest/api/3/search/jql`).
