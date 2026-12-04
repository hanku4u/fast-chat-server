"""``GET /_fcs/v1/agents``: the agent catalogue for frontends."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from fast_chat_server.api.deps import Auth, Server

router = APIRouter()


@router.get("/agents")
async def list_agents(server: Server, requester: Auth) -> dict[str, Any]:
    agents = []
    for user_id, agent in server.agents.agents.items():
        agents.append(
            {
                "user_id": user_id,
                "display_name": agent.display_name,
                "description": agent.description,
                "avatar_url": agent.avatar_url,
                "model": agent.model_name,
                "triggers": [t.description for t in agent.triggers],
                "commands": [t.prefix for t in agent.triggers if hasattr(t, "prefix")],
                "tools": agent.tools_summary(),
                "reply_mode": agent.reply_mode,
            }
        )
    return {"agents": agents}
