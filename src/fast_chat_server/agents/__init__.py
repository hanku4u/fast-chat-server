"""LLM agents as Matrix users, built on Pydantic AI (``pip install 'fast-chat-server[agents]'``).

from fast_chat_server.agents import MatrixAgent, AgentContext, on

helpdesk = MatrixAgent(
    localpart="helpdesk",
    model="anthropic:claude-sonnet-5-5",
    instructions="You are the IT helpdesk.",
    triggers=[on.mention(), on.direct_message(), on.command("!ticket")],
)

@helpdesk.tool
async def lookup_ticket(ctx: RunContext[AgentContext[None]], ticket_id: int) -> str:
    ...

matrix.agents.register(helpdesk)
"""

from fast_chat_server.agents.agent import MatrixAgent
from fast_chat_server.agents.artifacts import Artifact
from fast_chat_server.agents.context import AgentContext, RoomHandle
from fast_chat_server.agents.triggers import Trigger, TriggerInput, on
from fast_chat_server.services.connections import ConnectionNeeded, ServiceConnection

__all__ = [
    "AgentContext",
    "Artifact",
    "ConnectionNeeded",
    "MatrixAgent",
    "RoomHandle",
    "ServiceConnection",
    "Trigger",
    "TriggerInput",
    "on",
]
