"""Stored events → the client event format (spec: "Client Event")."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.core.redaction import redact_event
from fast_chat_server.core.room_versions import get_room_version
from fast_chat_server.services.events import load_event_json
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import Event, EventTxnId, Room

CLIENT_KEYS = ("content", "event_id", "origin_server_ts", "sender", "type", "state_key", "room_id")


def strip_state(event: dict[str, Any]) -> dict[str, Any]:
    """The "stripped state" form used for invites."""
    return {k: event[k] for k in ("type", "state_key", "sender", "content") if k in event}


class EventSerializer:
    def __init__(self) -> None:
        self._versions: dict[str, str] = {}

    async def _room_versions(self, session: AsyncSession, room_ids: set[str]) -> dict[str, str]:
        missing = room_ids - set(self._versions)
        if missing:
            rows = await session.execute(
                select(Room.room_id, Room.room_version).where(Room.room_id.in_(missing))
            )
            self._versions.update({str(k): str(v) for k, v in rows.all()})
        return self._versions

    async def serialize(
        self,
        session: AsyncSession,
        rows: Sequence[Event],
        *,
        user_id: str | None = None,
        device_id: str | None = None,
        include_room_id: bool = True,
    ) -> list[dict[str, Any]]:
        if not rows:
            return []
        versions = await self._room_versions(session, {r.room_id for r in rows})
        extra_ids = {r.redacted_by for r in rows if r.redacted_by} | {
            r.replaces_state for r in rows if r.replaces_state
        }
        extra: dict[str, Event] = {}
        if extra_ids:
            result = await session.execute(select(Event).where(Event.event_id.in_(extra_ids)))
            extra = {e.event_id: e for e in result.scalars()}
        txn_ids: dict[str, str] = {}
        if user_id and device_id:
            txn_rows = await session.execute(
                select(EventTxnId.event_id, EventTxnId.txn_id).where(
                    EventTxnId.user_id == user_id,
                    EventTxnId.device_id == device_id,
                    EventTxnId.event_id.in_([r.event_id for r in rows]),
                )
            )
            txn_ids = {event_id: txn_id for event_id, txn_id in txn_rows.all()}

        now = now_ms()
        out = []
        for row in rows:
            version = get_room_version(versions[row.room_id])
            pdu = load_event_json(row.json, row.event_id)
            unsigned: dict[str, Any] = {"age": max(0, now - row.origin_server_ts)}
            if row.redacted_by and row.redacted_by in extra:
                pdu = redact_event(pdu, version)
                redaction = extra[row.redacted_by]
                unsigned["redacted_because"] = self._client_event(
                    load_event_json(redaction.json, redaction.event_id),
                    {},
                    version.redacts_in_content,
                    include_room_id,
                )
            if row.replaces_state:
                unsigned["replaces_state"] = row.replaces_state
                prev = extra.get(row.replaces_state)
                if prev is not None and not prev.redacted_by:
                    unsigned["prev_content"] = load_event_json(prev.json, prev.event_id)["content"]
                    unsigned["prev_sender"] = prev.sender
            if row.event_id in txn_ids:
                unsigned["transaction_id"] = txn_ids[row.event_id]
            out.append(
                self._client_event(pdu, unsigned, version.redacts_in_content, include_room_id)
            )
        return out

    @staticmethod
    def _client_event(
        pdu: dict[str, Any],
        unsigned: dict[str, Any],
        redacts_in_content: bool,
        include_room_id: bool,
    ) -> dict[str, Any]:
        event = {k: pdu[k] for k in CLIENT_KEYS if k in pdu}
        if not include_room_id:
            event.pop("room_id", None)
        if pdu.get("type") == "m.room.redaction":
            redacts = pdu["content"].get("redacts") if redacts_in_content else pdu.get("redacts")
            if redacts:
                event["redacts"] = redacts
        event["unsigned"] = unsigned
        return event
