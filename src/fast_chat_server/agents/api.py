"""``/_fcs/v1``: the agent catalogue, the caller's own LLM provider for agents that
run on it, and their connections to company services for agent tools. Mounted when
agents are used."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from fast_chat_server.api.deps import Auth, Body, Server

router = APIRouter()


@router.get("/agents")
async def list_agents(server: Server, requester: Auth) -> dict[str, Any]:
    runtime = server.agents
    connected = await server.connections.connected(requester.user_id)
    agents = []
    for user_id, agent in runtime.agents.items():
        own = runtime.uses_user_credentials(agent)
        agents.append(
            {
                "user_id": user_id,
                "display_name": agent.display_name,
                "description": agent.description,
                "avatar_url": agent.avatar_url,
                # Agents on people's own providers run whatever model they chose.
                "model": None if own else agent.model_name,
                "credentials": "user" if own else "server",
                "triggers": [t.description for t in agent.triggers],
                "commands": [t.prefix for t in agent.triggers if hasattr(t, "prefix")],
                "tools": agent.tools_summary(),
                "reply_mode": agent.reply_mode,
                # Company services it needs the caller to have connected.
                "connections": [
                    {
                        "id": service_id,
                        "name": server.connections.name_of(service_id),
                        "connected": service_id in connected,
                    }
                    for service_id in agent.connections
                ],
                "approval_by": agent.approval_by,
            }
        )
    provider = await server.llm.load(requester.user_id)
    return {"agents": agents, "provider_configured": provider is not None}


@router.get("/account/llm")
async def get_provider(server: Server, requester: Auth) -> dict[str, Any]:
    """The caller's provider (never their key), what they may choose, and what
    agents spent on it in the last 30 days."""
    llm = server.llm
    return {
        "available": llm.available,
        "provider": await llm.get(requester.user_id) if llm.available else None,
        "options": llm.options(),
        "usage": await llm.usage(requester.user_id),
    }


@router.put("/account/llm")
async def save_provider(server: Server, requester: Auth, body: Body) -> dict[str, Any]:
    """Set up the caller's provider. Leave ``api_key`` out to keep the saved one
    (same provider and base URL only); ``""`` for servers that need no key."""
    return {
        "provider": await server.llm.save(
            requester.user_id,
            body.get("provider"),
            body.get("model"),
            body.get("base_url"),
            body.get("api_key"),
        )
    }


@router.delete("/account/llm")
async def remove_provider(server: Server, requester: Auth) -> dict[str, Any]:
    return {"removed": await server.llm.remove(requester.user_id)}


@router.post("/account/llm/models")
async def list_models(server: Server, requester: Auth, body: Body) -> dict[str, Any]:
    """The models a provider offers. Also checks the base URL and key work."""
    return {
        "models": await server.llm.list_models(
            requester.user_id, body.get("provider"), body.get("base_url"), body.get("api_key")
        )
    }


@router.get("/account/connections")
async def get_connections(server: Server, requester: Auth) -> dict[str, Any]:
    """The company services the caller may connect, each with their connection or
    ``null`` (never the token)."""
    return await server.connections.account(requester.user_id)


@router.put("/account/connections/{service_id}")
async def save_connection(
    server: Server, requester: Auth, service_id: str, body: Body
) -> dict[str, Any]:
    """Connect a service: ``token`` (and ``username`` for services that use basic
    auth). The token is checked against the service first. Leave ``token`` out to
    check the saved one again."""
    return {
        "connection": await server.connections.save(
            requester.user_id, service_id, body.get("token"), body.get("username")
        )
    }


@router.delete("/account/connections/{service_id}")
async def remove_connection(server: Server, requester: Auth, service_id: str) -> dict[str, Any]:
    return {"removed": await server.connections.remove(requester.user_id, service_id)}
