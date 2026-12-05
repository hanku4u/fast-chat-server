"""Other servers' signing keys: fetched from ``/_matrix/key/v2/server`` and cached."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from fast_chat_server.core.hashing import HashMismatchError, check_content_hash
from fast_chat_server.core.redaction import redact_event
from fast_chat_server.core.room_versions import RoomVersion
from fast_chat_server.core.signing import SignatureError, VerifyKey, verify_signed_json
from fast_chat_server.storage.models import RemoteServerKey

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

# Refetch keys we cached this long ago even if they claim to be valid for longer.
MAX_CACHE_MS = 24 * 3600 * 1000
# Don't refetch a server's keys more often than this when a key ID is unknown.
MIN_REFETCH_MS = 60 * 1000


class KeyNotFoundError(SignatureError):
    pass


def _now() -> int:
    return int(time.time() * 1000)


class KeyRing:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._memory: dict[tuple[str, str], tuple[VerifyKey, int]] = {}
        self._last_fetch: dict[str, int] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    async def get_key(
        self, server_name: str, key_id: str, *, at_ts: int | None = None
    ) -> VerifyKey:
        """A verify key valid at ``at_ts`` (default: now)."""
        at = _now() if at_ts is None else at_ts
        if server_name == self.server.settings.server_name:
            own = self.server.signing_key.verify_key
            if own.key_id == key_id:
                return own
            old = self.server.settings.old_verify_keys.get(key_id)
            if old is not None and old.expired_ts >= at:
                return VerifyKey.from_base64(key_id, old.key)
            raise KeyNotFoundError(f"unknown local key {key_id}")
        cached = self._memory.get((server_name, key_id))
        if cached is not None and cached[1] >= at:
            return cached[0]
        async with self.server.db.read() as session:
            row = (
                await session.execute(
                    select(RemoteServerKey).where(
                        RemoteServerKey.server_name == server_name,
                        RemoteServerKey.key_id == key_id,
                    )
                )
            ).scalar_one_or_none()
        if row is not None and _now() - row.fetched_ts < MAX_CACHE_MS:
            valid_until = row.expired_ts or row.valid_until_ts
            if valid_until >= at:
                key = VerifyKey.from_base64(key_id, row.verify_key)
                self._memory[(server_name, key_id)] = (key, valid_until)
                return key
        await self._fetch(server_name)
        cached = self._memory.get((server_name, key_id))
        if cached is None or cached[1] < at:
            raise KeyNotFoundError(f"no valid key {key_id} for {server_name}")
        return cached[0]

    async def _fetch(self, server_name: str) -> None:
        if _now() - self._last_fetch.get(server_name, 0) < MIN_REFETCH_MS:
            return
        self._last_fetch[server_name] = _now()
        try:
            body = await self.server.federation.client.get_json(
                server_name, "/_matrix/key/v2/server", signed=False
            )
        except Exception as exc:
            logger.warning("could not fetch keys of %s: %s", server_name, exc)
            return
        await self.store_keys(server_name, body)

    async def store_keys(self, server_name: str, body: dict[str, Any]) -> None:
        """Validate a server-keys response (self-signed) and cache its keys."""
        if body.get("server_name") != server_name:
            raise SignatureError("server_name mismatch in key response")
        verify_keys = {
            key_id: VerifyKey.from_base64(key_id, data["key"])
            for key_id, data in (body.get("verify_keys") or {}).items()
        }
        signed_by = (body.get("signatures") or {}).get(server_name, {})
        if not any(k in verify_keys for k in signed_by):
            raise SignatureError("key response is not self-signed")
        for key_id in signed_by:
            if key_id in verify_keys:
                verify_signed_json(body, server_name, verify_keys[key_id])
        valid_until = min(int(body.get("valid_until_ts", 0)), _now() + 7 * 24 * 3600 * 1000)
        now = _now()
        rows: list[tuple[str, str, int, int | None]] = [
            (key_id, key.public_base64, valid_until, None) for key_id, key in verify_keys.items()
        ]
        for key_id, data in (body.get("old_verify_keys") or {}).items():
            rows.append(
                (
                    key_id,
                    data["key"],
                    int(data.get("expired_ts", 0)),
                    int(data.get("expired_ts", 0)),
                )
            )
        for key_id, public, until, expired in rows:
            self._memory[(server_name, key_id)] = (
                VerifyKey.from_base64(key_id, public),
                expired or until,
            )
        # Persist in the background: callers may be inside a write transaction
        # (e.g. co-signing an invite), and SQLite allows one writer.
        task = asyncio.create_task(self._persist(server_name, rows, now))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _persist(
        self, server_name: str, rows: list[tuple[str, str, int, int | None]], now: int
    ) -> None:
        try:
            async with self.server.transaction() as session:
                for key_id, public, until, expired in rows:
                    row = await session.get(RemoteServerKey, (server_name, key_id))
                    if row is None:
                        row = RemoteServerKey(server_name=server_name, key_id=key_id)
                        session.add(row)
                    row.verify_key = public
                    row.valid_until_ts = until
                    row.expired_ts = expired
                    row.fetched_from = server_name
                    row.fetched_ts = now
        except Exception:
            logger.exception("could not store keys of %s", server_name)

    async def verify_json(
        self,
        obj: dict[str, Any],
        server_name: str,
        *,
        at_ts: int | None = None,
        strict: bool = True,
    ) -> None:
        """Require at least one valid signature from ``server_name`` on ``obj``."""
        key_ids = [
            k
            for k in ((obj.get("signatures") or {}).get(server_name) or {})
            if k.startswith("ed25519:")
        ]
        if not key_ids:
            raise SignatureError(f"not signed by {server_name}")
        errors = []
        for key_id in key_ids:
            try:
                key = await self.get_key(server_name, key_id, at_ts=at_ts)
                verify_signed_json(obj, server_name, key, strict=strict)
                return
            except SignatureError as exc:
                errors.append(str(exc))
        raise SignatureError("; ".join(errors))

    async def verify_event(self, event: dict[str, Any], version: RoomVersion) -> dict[str, Any]:
        """Check an incoming PDU's signatures and content hash (``event_id`` is ignored).

        Returns the event to store: itself, or its redacted form if the content
        hash doesn't match (the spec's rule). Raises SignatureError if unsigned.
        """
        from fast_chat_server.core.ids import UserID

        pdu = {k: v for k, v in event.items() if k != "event_id"}
        redacted = redact_event(pdu, version)
        servers = {UserID.parse(event["sender"]).server_name}
        via = (event.get("content") or {}).get("join_authorised_via_users_server")
        if (
            event.get("type") == "m.room.member"
            and isinstance(via, str)
            and version.restricted_join_rule
        ):
            servers.add(UserID.parse(via).server_name)
        ts = int(event.get("origin_server_ts", 0))
        for server_name in servers:
            await self.verify_json(
                redacted, server_name, at_ts=min(ts, _now()), strict=version.strict_canonicaljson
            )
        try:
            check_content_hash(pdu, version)
        except HashMismatchError:
            logger.warning("content hash mismatch on %s; storing redacted", event.get("event_id"))
            return redacted
        return event
