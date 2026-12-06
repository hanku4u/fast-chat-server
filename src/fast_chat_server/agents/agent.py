"""``MatrixAgent``: a Matrix user backed by a Pydantic AI agent."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Generic, Literal

from pydantic_ai import Agent
from pydantic_ai.usage import UsageLimits

from fast_chat_server.agents.context import AgentContext, AppDepsT
from fast_chat_server.agents.documents import document_tools
from fast_chat_server.agents.triggers import Trigger, on
from fast_chat_server.core.ids import UserID

ReplyMode = Literal["auto", "thread", "reply", "message"]
Credentials = Literal["server", "user"]
Approvers = Literal["power_level", "requester"]
DepsFactory = Callable[[AgentContext[Any]], "AppDepsT | Awaitable[AppDepsT]"]
RoomFilter = Sequence[str] | Callable[[str], bool] | None


class MatrixAgent(Generic[AppDepsT]):
    """An LLM agent that lives in Matrix rooms as ``@<localpart>:<server_name>``.

    It wraps (and exposes as ``.agent``) a ``pydantic_ai.Agent`` whose deps are an
    :class:`AgentContext`. Define tools with ``@my_agent.tool``; pass
    ``requires_approval=True`` for tools a human must approve in the room first.

    Args:
        localpart: the agent's user ID local part (``helpdesk`` → ``@helpdesk:server``).
        model: any Pydantic AI model name (e.g. ``"anthropic:claude-sonnet-5-5"``) or Model.
        instructions: system instructions for the model.
        triggers: when to respond (default: mentions and direct messages).
        deps_factory: builds your app dependencies for each run; available as
            ``ctx.deps.app`` in tools. May be async.
        history_limit: how many earlier messages to give the model as context.
        reply_mode: ``"thread"``, ``"reply"``, ``"message"`` or ``"auto"`` (threads
            in group rooms, plain messages in direct messages).
        allowed_rooms: room IDs (or a predicate) the agent may respond in.
        trust_remote_users: respond to users from other (federated) servers (and
            accept their invites and approvals).
        auto_join: join rooms the agent is invited to (when the room is allowed and
            the inviter trusted).
        approval_power_level: power level needed to approve tool calls.
        max_runs_per_minute: per room; extra triggers are ignored.
        usage_limits: Pydantic AI usage limits for each run (tokens, requests).
        markdown: send answers with their Markdown rendered as HTML
            (``formatted_body``), so clients show headings, lists, tables and code.
            ``body`` keeps the Markdown text either way.
        credentials: whose model and key runs it: ``"server"`` (``model``, on the
            operator's key) or ``"user"`` (the provider and model the person asking
            set up in their settings; ``model`` is then not used). ``None``: the
            server's ``agents.credentials`` setting.
        connections: ids of company services (``agents.connections``) the agent
            needs: people who haven't connected them are asked to before it answers.
            Tools reach them with ``await ctx.deps.connection(id)``.
        approval_by: who may approve tool calls: ``"power_level"`` (anyone with
            ``approval_power_level``) or ``"requester"`` (only the person who asked,
            whose access the tools use). ``None``: ``"requester"`` for agents with
            ``connections``, ``"power_level"`` otherwise. Anyone who may approve, and
            the requester, may deny.
        artifacts: let the model write documents (Markdown, text, CSV) that people
            can open, download and edit: it gets ``create_document``,
            ``update_document`` and ``read_document`` tools, and the room's documents
            (their latest versions) in its instructions.
        agent: adopt an existing ``pydantic_ai.Agent`` instead of creating one.
    """

    def __init__(
        self,
        *,
        localpart: str,
        model: Any = None,
        instructions: str | None = None,
        display_name: str | None = None,
        description: str = "",
        avatar_url: str | None = None,
        triggers: Sequence[Trigger] | None = None,
        deps_factory: DepsFactory[AppDepsT] | None = None,
        history_limit: int = 30,
        reply_mode: ReplyMode = "auto",
        allowed_rooms: RoomFilter = None,
        trust_remote_users: bool = False,
        approval_power_level: int = 50,
        auto_join: bool = True,
        max_runs_per_minute: int = 20,
        usage_limits: UsageLimits | None = None,
        markdown: bool = True,
        credentials: Credentials | None = None,
        connections: Sequence[str] = (),
        approval_by: Approvers | None = None,
        artifacts: bool = False,
        agent: Agent[AgentContext[AppDepsT], str] | None = None,
        **agent_kwargs: Any,
    ) -> None:
        UserID.parse(f"@{localpart}:example.org", strict=True)
        self.localpart = localpart
        self.display_name = display_name or localpart
        self.description = description
        self.avatar_url = avatar_url
        self.triggers: list[Trigger] = list(triggers or [on.mention(), on.direct_message()])
        self.deps_factory = deps_factory
        self.history_limit = history_limit
        self.reply_mode: ReplyMode = reply_mode
        self.allowed_rooms = allowed_rooms
        self.trust_remote_users = trust_remote_users
        self.approval_power_level = approval_power_level
        self.auto_join = auto_join
        self.max_runs_per_minute = max_runs_per_minute
        self.usage_limits = usage_limits
        self.markdown = markdown
        if credentials not in (None, "server", "user"):
            raise ValueError('credentials must be "server", "user" or None')
        self.credentials: Credentials | None = credentials
        if isinstance(connections, str):
            raise TypeError('connections is a list of service ids: connections=["jira"]')
        self.connections: list[str] = list(dict.fromkeys(connections))
        if approval_by not in (None, "power_level", "requester"):
            raise ValueError('approval_by must be "power_level", "requester" or None')
        self.approval_by: Approvers = approval_by or (
            "requester" if self.connections else "power_level"
        )
        self.artifacts = artifacts
        self.user_id: str | None = None  # set when registered with a server
        if agent is None:
            agent = Agent(
                model,
                instructions=instructions,
                deps_type=AgentContext,
                name=localpart,
                defer_model_check=True,
                **agent_kwargs,
            )
        self.agent: Agent[AgentContext[AppDepsT], str] = agent

    @classmethod
    def from_agent(
        cls, agent: Agent[Any, Any], *, localpart: str, **kwargs: Any
    ) -> MatrixAgent[Any]:
        """Put an existing Pydantic AI agent (with its tools) into Matrix."""
        return cls(localpart=localpart, agent=agent, **kwargs)

    # Tool decorators delegate to the wrapped agent, so the full Pydantic AI API applies.
    def tool(self, func: Any = None, /, **kwargs: Any) -> Any:
        return self.agent.tool(func, **kwargs) if func is not None else self.agent.tool(**kwargs)

    def tool_plain(self, func: Any = None, /, **kwargs: Any) -> Any:
        if func is not None:
            return self.agent.tool_plain(func, **kwargs)
        return self.agent.tool_plain(**kwargs)

    @property
    def model_name(self) -> str | None:
        model = self.agent.model
        if model is None:
            return None
        return str(getattr(model, "model_name", model))

    def room_allowed(self, room_id: str) -> bool:
        if self.allowed_rooms is None:
            return True
        if callable(self.allowed_rooms):
            return bool(self.allowed_rooms(room_id))
        return room_id in self.allowed_rooms

    async def build_app_deps(self, ctx: AgentContext[Any]) -> Any:
        if self.deps_factory is None:
            return None
        value = self.deps_factory(ctx)
        return await value if inspect.isawaitable(value) else value

    def extra_toolsets(self) -> list[Any]:
        """Toolsets the server adds to each run (``artifacts``)."""
        if not self.artifacts:
            return []
        return [document_tools()]

    def tools_summary(self) -> list[dict[str, Any]]:
        tools = []
        for toolset in [*self.agent.toolsets, *self.extra_toolsets()]:
            for name, tool in getattr(toolset, "tools", {}).items():
                tools.append(
                    {
                        "name": name,
                        "description": getattr(tool, "description", None),
                        "requires_approval": bool(getattr(tool, "requires_approval", False)),
                    }
                )
        return tools
