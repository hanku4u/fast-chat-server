"""Typing notifications (in-process; see note) and the user-data streams.

Typing state lives in memory. With several workers behind a load balancer, each
worker only sees typing updates it received itself. Moving it to the bus is a
Phase 4 item.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select

from fast_chat_server.services.events import MAIN_STREAM
from fast_chat_server.services.notifier import request_wake
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import AccountData, Receipt
from fast_chat_server.storage.streams import allocate_stream_positions

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

MAX_TYPING_TIMEOUT_MS = 120_000


class TypingTracker:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self.serial = 0
        self._rooms: dict[str, dict[str, int]] = {}
        self._room_serial: dict[str, int] = {}
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._reaper(), name="fcs-typing-reaper")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _changed(self, room_id: str) -> None:
        self.serial += 1
        self._room_serial[room_id] = self.serial
        await self.server.notifier.wake()

    async def set_typing(
        self, room_id: str, user_id: str, typing: bool, timeout_ms: int, *, remote: bool = False
    ) -> None:
        users = self._rooms.setdefault(room_id, {})
        if typing:
            users[user_id] = now_ms() + min(timeout_ms, MAX_TYPING_TIMEOUT_MS)
        elif users.pop(user_id, None) is None:
            return
        await self._changed(room_id)
        if not remote and self.server.federation.enabled:
            self.server.federation.outbound.send_edu(
                room_id, "m.typing", {"room_id": room_id, "user_id": user_id, "typing": typing}
            )

    def typing_users(self, room_id: str) -> list[str]:
        now = now_ms()
        return sorted(u for u, exp in self._rooms.get(room_id, {}).items() if exp > now)

    def changed_since(self, room_id: str, serial: int) -> bool:
        return self._room_serial.get(room_id, 0) > serial

    async def _reaper(self) -> None:
        while True:
            await asyncio.sleep(1)
            now = now_ms()
            for room_id, users in list(self._rooms.items()):
                expired = [u for u, exp in users.items() if exp <= now]
                for user in expired:
                    del users[user]
                if expired:
                    await self._changed(room_id)


class UserDataService:
    """Account data and read receipts. Both use the main stream for /sync."""

    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    async def set_account_data(
        self, user_id: str, room_id: str, data_type: str, content: dict[str, Any]
    ) -> None:
        async with self.server.transaction() as session:
            stream = await allocate_stream_positions(session, MAIN_STREAM)
            await session.execute(
                delete(AccountData).where(
                    AccountData.user_id == user_id,
                    AccountData.room_id == room_id,
                    AccountData.type == data_type,
                )
            )
            session.add(
                AccountData(
                    user_id=user_id,
                    room_id=room_id,
                    type=data_type,
                    content=json.dumps(content),
                    stream_id=stream,
                )
            )
            request_wake(session)

    async def get_account_data(
        self, user_id: str, room_id: str, data_type: str
    ) -> dict[str, Any] | None:
        async with self.server.db.read() as session:
            raw = (
                await session.execute(
                    select(AccountData.content).where(
                        AccountData.user_id == user_id,
                        AccountData.room_id == room_id,
                        AccountData.type == data_type,
                    )
                )
            ).scalar_one_or_none()
        return json.loads(raw) if raw is not None else None

    async def set_receipt(
        self,
        room_id: str,
        user_id: str,
        receipt_type: str,
        event_id: str,
        thread_id: str = "",
        *,
        remote: bool = False,
    ) -> None:
        async with self.server.transaction() as session:
            stream = await allocate_stream_positions(session, MAIN_STREAM)
            await session.execute(
                delete(Receipt).where(
                    Receipt.room_id == room_id,
                    Receipt.receipt_type == receipt_type,
                    Receipt.user_id == user_id,
                    Receipt.thread_id == thread_id,
                )
            )
            session.add(
                Receipt(
                    room_id=room_id,
                    receipt_type=receipt_type,
                    user_id=user_id,
                    thread_id=thread_id,
                    event_id=event_id,
                    ts=now_ms(),
                    stream_id=stream,
                )
            )
            request_wake(session)
        if not remote and receipt_type == "m.read" and self.server.federation.enabled:
            data: dict[str, Any] = {"ts": now_ms()}
            if thread_id:
                data["thread_id"] = thread_id
            self.server.federation.outbound.send_edu(
                room_id,
                "m.receipt",
                {room_id: {"m.read": {user_id: {"event_ids": [event_id], "data": data}}}},
            )
