"""A chat server with an assistant that works with GitLab, Jira and Confluence as
the person who asks.

Configure the services in the environment (see README.md next to this file), then::

    uv run uvicorn app:app --port 8008 --timeout-graceful-shutdown 5

People connect their own accounts in their profile (Connections). The assistant
gets the tools of every service that is configured.
"""

from __future__ import annotations

import os

from company_tools import confluence_tools, gitlab_tools, jira_tools

from fast_chat_server import MatrixServer, Settings
from fast_chat_server.agents import MatrixAgent

settings = Settings()
matrix = MatrixServer(settings)

# The tools for each configured service, by its id in FCS_AGENTS__CONNECTIONS.
TOOLS = {"gitlab": gitlab_tools, "jira": jira_tools, "confluence": confluence_tools}
configured = [s.id for s in settings.agents.connections if s.id in TOOLS]

assistant: MatrixAgent[None] = MatrixAgent(
    localpart="assistant",
    display_name="Assistant",
    description="Works with GitLab, Jira and Confluence as you: connect them in your profile.",
    model=os.environ.get("ASSISTANT_MODEL", "openai:gpt-5-mini"),
    instructions=(
        "You help people in a team chat with their GitLab merge requests and issues, "
        "Jira issues and Confluence pages. Your tools act as the person who asks, with "
        "their access. Look things up before answering; keep answers short and include "
        "links. Before changing anything (comments, new issues or pages), say exactly "
        "what you will write."
    ),
    toolsets=[TOOLS[service_id](service_id) for service_id in configured],
    # The tools ask for a connection when they need it, so people who only use
    # Jira don't have to connect GitLab too. Without connections=[...], approvals
    # default to anyone with the power level: only the asker should approve what
    # acts as them.
    approval_by="requester",
)
matrix.agents.register(assistant)

app = matrix.asgi_app
