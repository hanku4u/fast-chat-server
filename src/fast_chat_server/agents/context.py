"""What agent tools see: ``ctx.deps`` is an :class:`AgentContext`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from sqlalchemy import select

from fast_chat_server.services.serialize import EventSerializer
from fast_chat_server.storage.models import Event

if TYPE_CHECKING:
    from fast_chat_server.agents.agent import MatrixAgent
    from fast_chat_server.app import MatrixServer
    from fast_chat_server.services.connections import ServiceConnection

AppDepsT = TypeVar("AppDepsT")


class RoomHandle:
    """A narrow API for acting in one room as the agent's user."""

    def __init__(self, server: MatrixServer, room_id: str, user_id: str) -> None:
        self.server = server
        self.room_id = room_id
        self.user_id = user_id

    async def send_event(
        self, event_type: str, content: dict[str, Any], state_key: str | None = None
    ) -> str:
        async with self.server.transaction() as session:
            event = await self.server.events.create_event(
                session,
                room_id=self.room_id,
                sender=self.user_id,
                event_type=event_type,
                content=content,
                state_key=state_key,
            )
        return str(event["event_id"])

    async def send_text(self, body: str, **extra: Any) -> str:
        return await self.send_event("m.room.message", {"msgtype": "m.text", "body": body, **extra})

    async def send_markdown(self, body: str, **extra: Any) -> str:
        """Send Markdown text, with its HTML rendering as ``formatted_body``."""
        from fast_chat_server.agents.formatting import markdown_content  # agents extra

        return await self.send_text(body, **markdown_content(body), **extra)

    async def send_notice(self, body: str, **extra: Any) -> str:
        return await self.send_event(
            "m.room.message", {"msgtype": "m.notice", "body": body, **extra}
        )

    async def react(self, event_id: str, key: str) -> str:
        return await self.send_event(
            "m.reaction",
            {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}},
        )

    async def state(self, event_type: str, state_key: str = "") -> dict[str, Any] | None:
        async with self.server.db.read() as session:
            state = await self.server.events.current_state(session, self.room_id)
        event = state.get((event_type, state_key))
        return dict(event["content"]) if event else None

    async def members(self) -> list[str]:
        async with self.server.db.read() as session:
            state = await self.server.events.current_state(session, self.room_id)
        return sorted(
            k
            for (t, k), e in state.items()
            if t == "m.room.member" and e["content"].get("membership") == "join"
        )

    async def history(self, limit: int = 20) -> list[dict[str, Any]]:
        """Recent events (client format), oldest first."""
        async with self.server.db.read() as session:
            rows = list(
                (
                    await session.execute(
                        select(Event)
                        .where(Event.room_id == self.room_id)
                        .order_by(Event.stream_ordering.desc())
                        .limit(limit)
                    )
                ).scalars()
            )
            events = await EventSerializer().serialize(session, list(reversed(rows)))
        return events


@dataclass
class AgentContext(Generic[AppDepsT]):
    """Passed to tools as ``ctx.deps``.

    ``app`` holds whatever your ``deps_factory`` returned (DB sessions, API clients, ...).
    """

    server: MatrixServer
    agent: MatrixAgent[Any]
    room: RoomHandle
    event: dict[str, Any]
    sender: str
    run_id: str
    app: AppDepsT = field(default=None)  # type: ignore[assignment]

    @property
    def server_name(self) -> str:
        return self.server.settings.server_name

    async def connection(self, service_id: str) -> ServiceConnection:
        """An HTTP client for a company service (``agents.connections``) with the
        token of the person who asked: tools act with their access. If they haven't
        connected it (or the service refused their token), this raises
        :class:`ConnectionNeeded`: the run stops and they're asked to connect."""
        return await self.server.connections.connect(self.sender, service_id)
