"""Artifacts: documents (Markdown, plain text, CSV) shared in a room, with versions.

An artifact is a file message (``m.file``) with an ``fcs.artifact`` field::

    {
      "msgtype": "m.file",
      "body": "Release notes",            # the title (version 2+: "Release notes (version 2)")
      "filename": "release-notes.md",
      "url": "mxc://example.org/abc",
      "info": {"mimetype": "text/markdown; charset=utf-8", "size": 1234},
      "fcs.artifact": {"id": "a1b2c3d4e5f6", "kind": "markdown",
                       "title": "Release notes", "version": 1}
    }

A new version is another such message with the same ``id`` and the next
``version``, sent by anyone in the room (an agent, or a person editing it). The
latest version is the newest message for that ``id`` in the room. Clients that
don't know artifacts show an ordinary file; downloads and federation work as for
any file.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from fast_chat_server.services.events import load_event_json, visible_event
from fast_chat_server.storage.models import Event

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

ARTIFACT_FIELD = "fcs.artifact"
#: kind → (file extension, content type)
KINDS: dict[str, tuple[str, str]] = {
    "markdown": (".md", "text/markdown"),
    "text": (".txt", "text/plain"),
    "csv": (".csv", "text/csv"),
}
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_TITLE = 200
#: The most of a document read back (characters); the rest is cut.
MAX_READ_CHARS = 200_000
#: How many recent messages are searched for artifacts.
SCAN_LIMIT = 5_000


@dataclass(frozen=True)
class Artifact:
    """One version of an artifact, as sent in the room."""

    id: str
    kind: str
    title: str
    version: int
    event_id: str
    sender: str
    origin_server_ts: int
    url: str
    filename: str
    size: int | None = None

    @property
    def mimetype(self) -> str:
        return KINDS[self.kind][1] + "; charset=utf-8"

    def describe(self) -> str:
        """One line for a model: what it is and how to refer to it."""
        return f'document "{self.title}" ({self.kind}, id {self.id}, version {self.version})'


def new_artifact_id() -> str:
    return secrets.token_hex(6)


def parse_artifact(event: dict[str, Any]) -> Artifact | None:
    """The artifact a message carries, or None (not one, or malformed)."""
    if event.get("type") != "m.room.message":
        return None
    content = event.get("content")
    if not isinstance(content, dict) or content.get("msgtype") != "m.file":
        return None
    meta = content.get(ARTIFACT_FIELD)
    url = content.get("url")
    if not isinstance(meta, dict) or not isinstance(url, str) or not url.startswith("mxc://"):
        return None
    artifact_id, kind, title, version = (
        meta.get("id"),
        meta.get("kind"),
        meta.get("title"),
        meta.get("version"),
    )
    if not isinstance(artifact_id, str) or not ID.match(artifact_id):
        return None
    if kind not in KINDS or not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return None
    info = content.get("info")
    size = info.get("size") if isinstance(info, dict) else None
    filename = content.get("filename")
    return Artifact(
        id=artifact_id,
        kind=kind,
        title=title.strip()[:MAX_TITLE],
        version=version,
        event_id=str(event.get("event_id")),
        sender=str(event.get("sender")),
        origin_server_ts=int(event.get("origin_server_ts") or 0),
        url=url,
        filename=filename if isinstance(filename, str) and filename else title + KINDS[kind][0],
        size=size if isinstance(size, int) and not isinstance(size, bool) else None,
    )


def artifact_filename(title: str, kind: str) -> str:
    """``Release notes`` → ``release-notes.md``."""
    stem = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80] or "document"
    return stem + KINDS[kind][0]


def artifact_content(
    url: str, size: int, *, artifact_id: str, kind: str, title: str, version: int
) -> dict[str, Any]:
    """The message content for one version (without ``m.relates_to``)."""
    return {
        "msgtype": "m.file",
        "body": title if version == 1 else f"{title} (version {version})",
        "filename": artifact_filename(title, kind),
        "url": url,
        "info": {"mimetype": KINDS[kind][1] + "; charset=utf-8", "size": size},
        ARTIFACT_FIELD: {"id": artifact_id, "kind": kind, "title": title, "version": version},
    }


async def room_artifacts(server: MatrixServer, room_id: str) -> list[Artifact]:
    """The latest version of each artifact in the room, most recently changed first."""
    async with server.db.read() as session:
        rows = (
            await session.execute(
                select(Event.event_id, Event.json)
                .where(
                    Event.room_id == room_id,
                    Event.type == "m.room.message",
                    visible_event(),
                    Event.redacted_by.is_(None),
                    Event.json.contains(f'"{ARTIFACT_FIELD}"'),
                )
                .order_by(Event.stream_ordering.desc())
                .limit(SCAN_LIMIT)
            )
        ).all()
    latest: dict[str, Artifact] = {}
    for event_id, raw in rows:
        artifact = parse_artifact(load_event_json(raw, event_id))
        if artifact is not None and artifact.id not in latest:
            latest[artifact.id] = artifact
    return list(latest.values())


async def read_artifact(server: MatrixServer, artifact: Artifact) -> str:
    """The text of one version (UTF-8; at most ``MAX_READ_CHARS`` characters)."""
    server_name, _, media_id = artifact.url.removeprefix("mxc://").partition("/")
    _, stored = await server.media.get(server_name, media_id)
    limit = MAX_READ_CHARS * 4  # bytes: UTF-8 is at most 4 per character
    data = bytearray()
    chunks = stored.chunks()
    try:
        async for chunk in chunks:
            data += chunk
            if len(data) >= limit:
                break
    finally:
        aclose = getattr(chunks, "aclose", None)
        if aclose is not None:
            await aclose()  # a generator holding a file or connection open
    return data[:limit].decode("utf-8", errors="replace")[:MAX_READ_CHARS]
