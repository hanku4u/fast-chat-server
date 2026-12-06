"""What agent tools see: ``ctx.deps`` is an :class:`AgentContext`."""

from __future__ import annotations

import mimetypes
import struct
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

# Types the platform's mimetypes table may not know.
_TEXT_TYPES = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".log": "text/plain",
    ".json": "application/json",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
}


def guess_mimetype(filename: str, text: bool) -> str:
    """The content type for a file name; text gets ``charset=utf-8``."""
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    mimetype = _TEXT_TYPES.get(suffix) or mimetypes.guess_type(filename)[0]
    if mimetype is None:
        mimetype = "text/plain" if text else "application/octet-stream"
    if text and (mimetype.startswith("text/") or mimetype.endswith(("json", "yaml"))):
        mimetype += "; charset=utf-8"
    return mimetype


def image_size(data: bytes) -> tuple[int, int] | None:
    """Width and height of a PNG or GIF (for clients to lay out the image)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return int(width), int(height)
    if data[:6] in (b"GIF87a", b"GIF89a"):
        width, height = struct.unpack("<HH", data[6:10])
        return int(width), int(height)
    return None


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

    async def send_file(
        self,
        data: bytes | str,
        filename: str,
        *,
        mimetype: str | None = None,
        caption: str | None = None,
        relates_to: dict[str, Any] | None = None,
        **extra: Any,
    ) -> str:
        """Upload ``data`` as the agent and send it as a file message.

        ``str`` data is sent as UTF-8 text. The content type is guessed from
        ``filename`` unless given. Images, videos and audio get their ``msgtype``
        (``m.image``, ...), anything else ``m.file``. ``caption`` is shown with the
        file (it becomes ``body``; without one, ``body`` is the file name).
        ``relates_to`` puts it in a thread or makes it a reply. Raises
        ``MatrixError`` (413) past ``media.max_upload_bytes`` or the agent's
        quota. Returns the event ID.
        """
        text = isinstance(data, str)
        raw = data.encode() if isinstance(data, str) else bytes(data)
        mimetype = mimetype or guess_mimetype(filename, text)
        url = await self.server.media.upload(self.user_id, raw, mimetype, filename)
        kind = mimetype.split("/", 1)[0]
        msgtype = {"image": "m.image", "video": "m.video", "audio": "m.audio"}.get(kind, "m.file")
        info: dict[str, Any] = {"mimetype": mimetype, "size": len(raw)}
        if msgtype == "m.image" and (size := image_size(raw)) is not None:
            info["w"], info["h"] = size
        content: dict[str, Any] = {
            "msgtype": msgtype,
            "body": caption or filename,
            "filename": filename,
            "url": url,
            "info": info,
            **extra,
        }
        if relates_to:
            content["m.relates_to"] = relates_to
        return await self.send_event("m.room.message", content)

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
    #: Where the agent's answer goes (``m.relates_to``: its thread, or a reply).
    reply_relation: dict[str, Any] | None = None

    @property
    def server_name(self) -> str:
        return self.server.settings.server_name

    async def send_file(
        self,
        data: bytes | str,
        filename: str,
        *,
        mimetype: str | None = None,
        caption: str | None = None,
    ) -> str:
        """Send a file where the answer goes (the same thread, or as a reply), so it
        shows up next to it. See :meth:`RoomHandle.send_file`."""
        return await self.room.send_file(
            data,
            filename,
            mimetype=mimetype,
            caption=caption,
            relates_to=self.reply_relation,
            **{"fcs.agent": {"agent": self.agent.user_id, "run_id": self.run_id, "status": "file"}},
        )

    async def connection(self, service_id: str) -> ServiceConnection:
        """An HTTP client for a company service (``agents.connections``) with the
        token of the person who asked: tools act with their access. If they haven't
        connected it (or the service refused their token), this raises
        :class:`ConnectionNeeded`: the run stops and they're asked to connect."""
        return await self.server.connections.connect(self.sender, service_id)
