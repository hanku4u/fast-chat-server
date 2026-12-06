"""A demo host application: fast-chat-server mounted into a FastAPI app, with two
demo agents and the example Vue client served from the same origin.

It shows the supported way to embed the server (``MatrixServer.install()``) and
gives the web client something to talk to without an LLM API key: the agents run
on scripted Pydantic AI ``FunctionModel``s that pick a tool from keywords. Set
``DEMO_MODEL`` (for example ``anthropic:claude-sonnet-5-5``, with the provider's
API key in the environment) to use a real model with the same tools instead.

Configuration is the usual ``FCS_*`` environment variables, plus:

* ``DEMO_WEB_DIR``: the built client (``examples/vue-client/dist``); served at ``/``
  when it exists.
* ``DEMO_MODEL``: a Pydantic AI model name; scripted models when unset.
* ``DEMO_HOST`` / ``DEMO_PORT``: where ``python examples/demo/server.py`` listens.

With ``FCS_AGENTS__CREDENTIALS_KEY`` set (``openssl rand -base64 32``), a third
agent, Writer, runs on each person's own AI provider: people set up OpenAI or a
server from ``FCS_AGENTS__ALLOWED_BASE_URLS`` in their profile first.

With a ``jira`` service in ``FCS_AGENTS__CONNECTIONS`` too, a fourth agent,
Tracker, works with Jira as the person who asks: they connect their Jira account
in their profile (Connections) with a personal access token first::

    FCS_AGENTS__CONNECTIONS='[{"id": "jira", "kind": "jira", "base_url": "https://jira.corp.example"}]'

Run it locally (SQLite, in-memory bus, mock GitLab on :9000)::

    uv run fcs mock-oidc --port 9000 &
    (cd examples/vue-client && npm ci && npm run build)
    FCS_SERVER_NAME=localhost FCS_PUBLIC_BASEURL=http://localhost:8008/chat \\
    FCS_AUTH__GITLAB__ISSUER=http://localhost:9000 FCS_AUTH__GITLAB__CLIENT_ID=fcs \\
    FCS_AUTH__GITLAB__CLIENT_SECRET=secret \\
    FCS_AUTH__GITLAB__ADMIN_GROUPS='["eng/chat-admins"]' \\
    FCS_AUTH__SSO_REDIRECT_ALLOWLIST='["http://localhost:8008/*"]' \\
    uv run python examples/demo/server.py

then open http://localhost:8008 and sign in as alice, bob or admin.
"""

from __future__ import annotations

import datetime as dt
import itertools
import os
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic_ai import RunContext
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from fast_chat_server import MatrixServer, Settings
from fast_chat_server.agents import AgentContext, MatrixAgent, on

CLIENT_PREFIX = "/chat"
MODEL = os.environ.get("DEMO_MODEL") or None

# --- scripted models ------------------------------------------------------------------


def _last_request_text(messages: list[ModelMessage]) -> str:
    """The newest user line ("Alice Anders: helper, what time is it?" -> the text)."""
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    line = part.content.strip().splitlines()[-1]
                    return line.split(": ", 1)[-1]
    return ""


def _tool_results(messages: list[ModelMessage]) -> list[ToolReturnPart | RetryPromptPart]:
    last = messages[-1] if messages else None
    if not isinstance(last, ModelRequest):
        return []
    return [p for p in last.parts if isinstance(p, ToolReturnPart | RetryPromptPart)]


def scripted(route: Any, help_text: str) -> FunctionModel:
    """A FunctionModel that calls ``route(text)``'s tool, then reports its result."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        results = _tool_results(messages)
        if results:
            text = "\n".join(
                str(r.content) if isinstance(r, ToolReturnPart) else "That didn't work."
                for r in results
            )
            return ModelResponse(parts=[TextPart(text)])
        call = route(_last_request_text(messages))
        if call is None:
            return ModelResponse(parts=[TextPart(help_text)])
        name, args = call
        return ModelResponse(parts=[ToolCallPart(name, args)])

    return FunctionModel(respond, model_name="scripted-demo")


# --- the helpdesk agent ----------------------------------------------------------------

TICKETS: dict[int, dict[str, str]] = {}
_ticket_ids = itertools.count(101)

HELPDESK_HELP = (
    "I'm a **scripted demo agent**. Try:\n\n"
    '- "what time is it?" (a tool call)\n'
    '- "who is in this room?" (a tool that reads the room)\n'
    '- "open a ticket: printer on floor 3 is jammed" (needs approval: react ✅ or ❌)\n'
    '- "list tickets" (an answer with a table)\n'
    '- "export tickets" (sends a CSV file)\n'
    '- "write a ticket report" (a document you can open, download and edit)'
)


def ticket_report() -> str:
    """The open tickets as a Markdown document."""
    lines = ["# Ticket report", "", f"{len(TICKETS)} open tickets.", ""]
    lines += [f"- **#{i}** {t['title']} (from {t['requester']})" for i, t in TICKETS.items()]
    return "\n".join(lines) + "\n"


def helpdesk_route(text: str) -> tuple[str, dict[str, Any]] | None:
    lowered = text.lower()
    if "ticket" in lowered and "report" in lowered:
        # A tool every agent made with artifacts=True has.
        return "create_document", {"title": "Ticket report", "content": ticket_report()}
    if "ticket" in lowered and "export" in lowered:
        return "export_tickets", {}
    if "ticket" in lowered and ("list" in lowered or "show" in lowered):
        return "list_tickets", {}
    if "ticket" in lowered or "issue" in lowered:
        title = re.split(r"ticket|issue", text, maxsplit=1, flags=re.I)[-1]
        title = title.strip(" :-,.\u2013\u2014") or "Untitled request"
        return "open_ticket", {"title": title}
    if "time" in lowered or "date" in lowered:
        return "current_time", {}
    if "who" in lowered or "member" in lowered:
        return "room_members", {}
    return None


helpdesk: MatrixAgent[None] = MatrixAgent(
    localpart="helpdesk",
    display_name="Helpdesk",
    description="Answers questions and opens tickets (opening one needs approval).",
    model=MODEL or scripted(helpdesk_route, HELPDESK_HELP),
    instructions=(
        "You are the department helpdesk. Be brief. Use your tools to answer questions "
        "about the time, the room's members and support tickets."
    ),
    triggers=[on.mention(), on.direct_message(), on.command("!help")],
    trust_remote_users=True,
    approval_power_level=50,
    artifacts=True,  # create_document, update_document, read_document
)


@helpdesk.tool_plain
def current_time() -> str:
    """The current date and time on the server."""
    now = dt.datetime.now(dt.UTC)
    return f"It's {now:%H:%M} UTC on {now:%A %d %B %Y}."


@helpdesk.tool
async def room_members(ctx: RunContext[AgentContext[None]]) -> str:
    """The users who are joined to this room."""
    members = await ctx.deps.room.members()
    return f"{len(members)} members: " + ", ".join(members)


@helpdesk.tool(requires_approval=True)  # type: ignore[untyped-decorator]
async def open_ticket(ctx: RunContext[AgentContext[None]], title: str) -> str:
    """Open a support ticket with the given title."""
    ticket_id = next(_ticket_ids)
    TICKETS[ticket_id] = {"title": title, "requester": ctx.deps.sender}
    return f"Opened ticket #{ticket_id}: {title}"


@helpdesk.tool_plain
def list_tickets() -> str:
    """List open support tickets."""
    if not TICKETS:
        return "There are no open tickets."
    # Markdown: agents' answers are rendered (here, as a table).
    rows = "\n".join(f"| #{i} | {t['title']} | `{t['requester']}` |" for i, t in TICKETS.items())
    return f"**{len(TICKETS)} open:**\n\n| Ticket | Title | From |\n|---|---|---|\n{rows}"


@helpdesk.tool
async def export_tickets(ctx: RunContext[AgentContext[None]]) -> str:
    """Send the open tickets as a CSV file."""
    lines = ["ticket,title,requester"]
    for ticket_id, t in TICKETS.items():
        title = t["title"].replace('"', '""')
        lines.append(f'{ticket_id},"{title}",{t["requester"]}')
    # Into the same thread (or as a reply) as the answer.
    await ctx.deps.send_file("\n".join(lines) + "\n", "tickets.csv", caption="Open tickets")
    return f"Sent tickets.csv ({len(TICKETS)} tickets)."


# --- the echo agent (threads in group rooms) ---------------------------------------------

echo: MatrixAgent[None] = MatrixAgent(
    localpart="echo",
    display_name="Echo",
    description="Repeats what you say. Mention it in a group room to see a threaded reply.",
    model=MODEL
    or FunctionModel(
        lambda messages, info: ModelResponse(
            parts=[TextPart(f"You said: {_last_request_text(messages)}")]
        ),
        model_name="scripted-echo",
    ),
    instructions="Repeat the user's last message back to them, prefixed with 'You said:'.",
    reply_mode="auto",
    trust_remote_users=True,
)


# --- the writer agent (runs on each person's own AI provider) ----------------------------

writer: MatrixAgent[None] = MatrixAgent(
    localpart="writer",
    display_name="Writer",
    description="Helps you write. Runs on your own AI provider: set one up in your profile.",
    instructions="You help people write: drafts, rewrites and summaries. Be brief.",
    credentials="user",  # the model and key of whoever asks
    trust_remote_users=True,
    artifacts=True,  # drafts are documents people can open, download and edit
)


# --- the tracker agent (works with Jira as the person who asks) --------------------------

TRACKER_HELP = (
    "I'm a scripted demo agent that works with Jira as you. Try:\n"
    '• "show my issues"\n'
    '• "comment on OPS-7: deploying now" (needs your approval: it posts as you)'
)


def tracker_route(text: str) -> tuple[str, dict[str, Any]] | None:
    lowered = text.lower()
    if "comment" in lowered:
        key = re.search(r"\b([A-Z][A-Z0-9]+-\d+)\b", text)
        body = text.split(":", 1)[1].strip() if ":" in text else "Looking into it."
        return "comment_on_issue", {"key": key.group(1) if key else "OPS-1", "text": body}
    if "issue" in lowered or "jira" in lowered:
        return "my_issues", {}
    return None


tracker: MatrixAgent[None] = MatrixAgent(
    localpart="tracker",
    display_name="Tracker",
    description="Works with Jira as you: connect your Jira account in your profile.",
    model=MODEL or scripted(tracker_route, TRACKER_HELP),
    instructions="You help people with their Jira issues, using your tools. Be brief.",
    connections=["jira"],  # people connect Jira before it answers them
)


@tracker.tool
async def my_issues(ctx: RunContext[AgentContext[None]]) -> str:
    """The Jira issues assigned to me that aren't resolved."""
    jira = await ctx.deps.connection("jira")  # with the asker's own token
    resp = await jira.get(
        "/rest/api/2/search",
        params={"jql": "assignee = currentUser() AND resolution = Unresolved"},
    )
    resp.raise_for_status()
    issues = resp.json().get("issues", [])
    if not issues:
        return "You have no open issues."
    return "Your open issues:\n" + "\n".join(
        f"{i['key']}: {i['fields']['summary']}" for i in issues
    )


@tracker.tool(requires_approval=True)  # type: ignore[untyped-decorator]
async def comment_on_issue(ctx: RunContext[AgentContext[None]], key: str, text: str) -> str:
    """Comment on a Jira issue, as me."""
    jira = await ctx.deps.connection("jira")
    resp = await jira.post(f"/rest/api/2/issue/{key}/comment", json={"body": text})
    resp.raise_for_status()
    return f"Commented on {key} as {jira.account_name or 'you'}."


# --- the host app ---------------------------------------------------------------------

settings = Settings()
matrix = MatrixServer(settings)
matrix.agents.register(helpdesk)  # before the app starts (before or after install())
matrix.agents.register(echo)
if settings.agents.has_credentials_key:
    matrix.agents.register(writer)
if any(s.id == "jira" for s in settings.agents.connections):
    matrix.agents.register(tracker)

app = FastAPI(title="fast-chat-server demo", docs_url=None, redoc_url=None)
matrix.install(app, client_prefix=CLIENT_PREFIX)


@app.get("/config.json", include_in_schema=False)
async def client_config() -> JSONResponse:
    """Runtime configuration for the web client (so one build serves every server)."""
    return JSONResponse(
        {
            "homeserver_url": matrix.client_base_url,
            "server_name": settings.server_name,
            "brand": os.environ.get("DEMO_BRAND", settings.server_name),
        }
    )


web_dir = Path(os.environ.get("DEMO_WEB_DIR", Path(__file__).parents[1] / "vue-client" / "dist"))
if web_dir.is_dir():
    app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("DEMO_HOST", "127.0.0.1"),
        port=int(os.environ.get("DEMO_PORT", "8008")),
        proxy_headers=True,
        timeout_graceful_shutdown=5,
    )
