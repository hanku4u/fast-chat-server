"""Other servers' media: fetched over federation when a local user asks, then kept.

``MediaService.get`` hands ``mxc://<other server>/...`` here. The first request
downloads the file from its origin with a signed federation request (spec v1.11
``/_matrix/federation/v1/media/download``), stores a copy in the media store under
``remote/<origin>/...`` and records it in ``remote_media``. Later requests are
served from the copy.

- Concurrent requests for the same media share one download (per process; across
  workers the database's primary key keeps one row, and both write the same key).
- A failed fetch is remembered for ``media.remote_retry_seconds``, so a down or
  unknown server isn't asked again on every request.
- Origins that federation settings don't allow are never contacted.
- Servers that predate v1.11 (``404 M_UNRECOGNIZED``) are asked on the deprecated
  ``/_matrix/media/v3/download`` path with ``allow_remote=false``, as the spec says.
- A ``Location`` redirect in the response is followed once, over HTTPS only, and
  never to an IP literal in a private, loopback or link-local range.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from fast_chat_server.core.ids import InvalidIdError, parse_server_name, random_string
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.federation.client import FederationError, q
from fast_chat_server.federation.multipart import (
    MultipartError,
    TooLarge,
    boundary_of,
    filename_of,
    read_media,
)
from fast_chat_server.media_store import MediaStore, StoredFile
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import RemoteMedia

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer
    from fast_chat_server.storage import Database

logger = logging.getLogger(__name__)

# How long the origin may take to start sending media that is still being uploaded.
REMOTE_UPLOAD_WAIT_MS = 20_000
# last_access_ts is refreshed at most this often per copy (it drives expiry).
TOUCH_INTERVAL_MS = 3600 * 1000
MAX_ERROR_BODY = 64 * 1024
MAX_REMEMBERED_FAILURES = 10_000
# How often the expiry sweep runs (one worker at a time), and its batch size.
SWEEP_INTERVAL_S = 3600
SWEEP_FIRST_DELAY_S = 60
SWEEP_LEASE_KEY = "media:remote_sweep"
PURGE_BATCH = 500
DAY_MS = 24 * 3600 * 1000


def remote_key(origin: str, media_id: str) -> str:
    return f"remote/{origin}/{media_id[:2]}/{media_id}"


def _not_found() -> MatrixError:
    return MatrixError(404, ErrCode.NOT_FOUND, "Media not found")


def _unavailable(origin: str) -> MatrixError:
    return MatrixError(502, ErrCode.UNKNOWN, f"Couldn't fetch the media from {origin}")


def _too_large() -> MatrixError:
    return MatrixError(502, ErrCode.TOO_LARGE, "The remote media is too large")


def check_redirect(url: str) -> None:
    """Refuse redirect targets that could reach this server's private network."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("redirect is not to an https URL")
    try:
        ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        return  # a host name
    if not ip.is_global:
        raise ValueError("redirect is to a private address")


async def purge_remote_copies(
    db: Database, store: MediaStore, older_than_ms: int, *, batch: int = PURGE_BATCH
) -> dict[str, int]:
    """Remove copies of other servers' media not viewed for ``older_than_ms``.

    Quarantined copies are kept: removing their row would lift the block. A copy
    viewed while the purge runs may lose its file; its next request fetches it
    again. Used by the background sweep, the admin API and ``fcs media``.
    """
    cutoff = now_ms() - older_than_ms
    removed = removed_bytes = 0
    while True:
        async with db.read() as session:
            rows = (
                await session.execute(
                    select(RemoteMedia.origin, RemoteMedia.media_id, RemoteMedia.size)
                    .where(
                        RemoteMedia.last_access_ts < cutoff,
                        RemoteMedia.quarantined.is_(False),
                    )
                    .order_by(RemoteMedia.last_access_ts)
                    .limit(batch)
                )
            ).all()
        if not rows:
            break
        done = []
        for origin, media_id, size in rows:
            try:
                await store.delete(remote_key(origin, media_id))
            except Exception:
                logger.exception("couldn't delete the copy of %s/%s", origin, media_id)
                continue
            done.append((origin, media_id, size))
        async with db.write() as session:
            for origin, media_id, _ in done:
                await session.execute(
                    delete(RemoteMedia).where(
                        RemoteMedia.origin == origin,
                        RemoteMedia.media_id == media_id,
                        RemoteMedia.last_access_ts < cutoff,
                    )
                )
        removed += len(done)
        removed_bytes += sum(size for _, _, size in done)
        if len(done) < len(rows) or len(rows) < batch:
            break  # store errors (don't retry them in a loop), or the last batch
    if removed:
        logger.info("removed %d unused copies of remote media (%d bytes)", removed, removed_bytes)
    return {"removed": removed, "bytes": removed_bytes}


class _Download:
    """Received bytes: written to a staging file, hashed and counted."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh = path.open("wb")
        self._sha = hashlib.sha256()
        self.size = 0
        self.content_type: str | None = None
        self.filename: str | None = None

    def write(self, data: bytes) -> None:
        self._sha.update(data)
        self._fh.write(data)
        self.size += len(data)

    def close(self) -> None:
        self._fh.close()

    @property
    def sha256(self) -> str:
        return self._sha.hexdigest()


async def _copy_body(resp: httpx.Response, write: Callable[[bytes], None], limit: int) -> None:
    length = resp.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit:
        raise TooLarge("media is too large")
    received = 0
    async for chunk in resp.aiter_bytes():
        received += len(chunk)
        if received > limit:
            raise TooLarge("media is too large")
        write(chunk)


async def _error_body(resp: httpx.Response) -> dict[str, Any]:
    data = b""
    async for chunk in resp.aiter_bytes():
        data += chunk
        if len(data) > MAX_ERROR_BODY:
            return {}
    try:
        body = json.loads(data)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


class RemoteMediaService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._inflight: dict[tuple[str, str], asyncio.Task[RemoteMedia]] = {}
        self._failures: dict[tuple[str, str], tuple[float, MatrixError]] = {}
        self._sweeper: asyncio.Task[None] | None = None

    # --- expiry ------------------------------------------------------------------------

    async def start(self) -> None:
        if self.server.settings.media.remote_cache_days > 0:
            self._sweeper = asyncio.create_task(self._sweep_forever(), name="fcs-media-sweep")

    async def stop(self) -> None:
        task, self._sweeper = self._sweeper, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _sweep_forever(self) -> None:
        await asyncio.sleep(SWEEP_FIRST_DELAY_S)  # not during startup
        while True:
            try:
                await self.sweep()
            except Exception:
                logger.exception("the remote media expiry sweep failed")
            await asyncio.sleep(SWEEP_INTERVAL_S)

    async def sweep(self) -> dict[str, int] | None:
        """Expire unused copies, unless another worker did so within the interval."""
        days = self.server.settings.media.remote_cache_days
        if days <= 0:
            return None
        lease_ms = int(SWEEP_INTERVAL_S * 1000 * 0.9)
        if not await self.server.bus.cache.add(SWEEP_LEASE_KEY, b"1", lease_ms):
            return None
        return await self.purge(int(days * DAY_MS))

    async def purge(self, older_than_ms: int) -> dict[str, int]:
        result = await purge_remote_copies(self.server.db, self.server.media.store, older_than_ms)
        self._failures.clear()
        return result

    # --- serving ---------------------------------------------------------------------

    async def get(
        self, origin: str, media_id: str, *, allow_fetch: bool = True
    ) -> tuple[RemoteMedia, StoredFile]:
        try:
            parse_server_name(origin)
        except (InvalidIdError, ValueError):
            raise _not_found() from None
        store = self.server.media.store
        key = remote_key(origin, media_id)
        async with self.server.db.read() as session:
            row = await session.get(RemoteMedia, (origin, media_id))
        if row is not None:
            if row.quarantined:
                raise _not_found()
            stored = await store.get(key)
            if stored is not None:
                await self._touch(row)
                return row, stored
            logger.warning("remote media %s has a row but no stored file; fetching again", key)

        settings = self.server.settings
        if not (allow_fetch and settings.media.remote_fetch and settings.federation.allows(origin)):
            raise _not_found()
        row = await self._fetch_once(origin, media_id)
        stored = await store.get(key)
        if stored is None:  # deleted between storing and now
            raise _not_found()
        return row, stored

    async def _touch(self, row: RemoteMedia) -> None:
        now = now_ms()
        if now - row.last_access_ts < TOUCH_INTERVAL_MS:
            return
        try:
            async with self.server.transaction() as session:
                current = await session.get(RemoteMedia, (row.origin, row.media_id))
                if current is not None:
                    current.last_access_ts = now
        except Exception:
            logger.exception("couldn't record access to remote media %s", row.media_id)

    async def _fetch_once(self, origin: str, media_id: str) -> RemoteMedia:
        """Fetch, sharing one download between concurrent requests and remembering
        failures for a while."""
        ident = (origin, media_id)
        failed = self._failures.get(ident)
        if failed is not None:
            if time.monotonic() < failed[0]:
                raise failed[1]
            del self._failures[ident]
        task = self._inflight.get(ident)
        if task is None:
            task = asyncio.create_task(self._fetch(origin, media_id))
            self._inflight[ident] = task
            task.add_done_callback(lambda _: self._inflight.pop(ident, None))
        try:
            # Shielded: one requester going away doesn't cancel the others' download.
            return await asyncio.shield(task)
        except MatrixError as exc:
            if exc.errcode != ErrCode.NOT_YET_UPLOADED:
                self._remember_failure(ident, exc)
            raise

    def _remember_failure(self, ident: tuple[str, str], exc: MatrixError) -> None:
        retry = self.server.settings.media.remote_retry_seconds
        if retry <= 0:
            return
        if len(self._failures) >= MAX_REMEMBERED_FAILURES:
            now = time.monotonic()
            self._failures = {k: v for k, v in self._failures.items() if v[0] > now}
            if len(self._failures) >= MAX_REMEMBERED_FAILURES:
                self._failures.clear()
        self._failures[ident] = (time.monotonic() + retry, exc)

    async def _fetch(self, origin: str, media_id: str) -> RemoteMedia:
        settings = self.server.settings.media
        store = self.server.media.store
        key = remote_key(origin, media_id)
        tmp = store.staging_dir / f"remote.{random_string(12)}.tmp"
        download = _Download(tmp)
        try:
            try:
                async with asyncio.timeout(settings.remote_timeout_seconds):
                    await self._download(origin, media_id, download, settings.remote_limit)
            except TimeoutError:
                logger.info("fetching %s from %s timed out", media_id, origin)
                raise _unavailable(origin) from None
            except TooLarge:
                raise _too_large() from None
            except (MultipartError, FederationError, ValueError) as exc:
                logger.info("couldn't fetch %s from %s: %s", media_id, origin, exc)
                raise _unavailable(origin) from None
            finally:
                download.close()
            await store.put(key, tmp)
            return await self._record(origin, media_id, download)
        finally:
            tmp.unlink(missing_ok=True)

    async def _record(self, origin: str, media_id: str, download: _Download) -> RemoteMedia:
        now = now_ms()
        content_type = (download.content_type or "").strip()
        if not content_type or len(content_type) > 255:
            content_type = "application/octet-stream"
        values = {
            "content_type": content_type,
            "upload_name": download.filename,
            "size": download.size,
            "sha256": download.sha256,
            "fetched_ts": now,
            "last_access_ts": now,
        }
        try:
            async with self.server.transaction() as session:
                row = await session.get(RemoteMedia, (origin, media_id))
                if row is None:
                    row = RemoteMedia(origin=origin, media_id=media_id, quarantined=False, **values)
                    session.add(row)
                else:  # the file had gone missing: same row, new file
                    for name, value in values.items():
                        setattr(row, name, value)
        except IntegrityError:
            # Another worker stored it at the same moment (same key, same file).
            async with self.server.db.read() as session:
                existing = await session.get(RemoteMedia, (origin, media_id))
            if existing is None:
                raise
            return existing
        logger.info("fetched %s/%s (%d bytes)", origin, media_id, download.size)
        return row

    async def _download(self, origin: str, media_id: str, download: _Download, limit: int) -> None:
        client = self.server.federation.client
        redirect: str | None = None
        legacy = False
        async with client.stream(
            origin,
            f"/_matrix/federation/v1/media/download/{q(media_id)}",
            query={"timeout_ms": REMOTE_UPLOAD_WAIT_MS},
            timeout=self.server.settings.media.remote_timeout_seconds,
        ) as resp:
            if resp.status_code == 200:
                boundary = boundary_of(resp.headers.get("content-type"))
                if boundary is None:
                    raise MultipartError("response is not multipart/mixed")
                part = await read_media(resp.aiter_bytes(), boundary, download.write, limit)
                redirect = part.location
                download.content_type = part.headers.get("content-type")
                download.filename = filename_of(part.headers.get("content-disposition"))
            else:
                body = await _error_body(resp)
                errcode = body.get("errcode")
                if resp.status_code in (400, 404) and errcode == ErrCode.UNRECOGNIZED:
                    legacy = True
                else:
                    self._raise_remote_error(origin, resp.status_code, errcode)
        if redirect is not None:
            await self._download_redirect(origin, redirect, download, limit)
        elif legacy:
            await self._download_legacy(origin, media_id, download, limit)

    @staticmethod
    def _raise_remote_error(origin: str, status: int, errcode: Any) -> None:
        if status == 404:
            raise _not_found()
        if errcode == ErrCode.TOO_LARGE:
            raise _too_large()
        if status == 504 and errcode == ErrCode.NOT_YET_UPLOADED:
            raise MatrixError(504, ErrCode.NOT_YET_UPLOADED, "The media hasn't been uploaded yet")
        logger.info("fetching media from %s: HTTP %d %s", origin, status, errcode or "")
        raise _unavailable(origin)

    async def _download_redirect(
        self, origin: str, url: str, download: _Download, limit: int
    ) -> None:
        check_redirect(url)
        timeout = self.server.settings.media.remote_timeout_seconds
        try:
            async with self.server.http.stream("GET", url, timeout=timeout) as resp:
                if resp.status_code != 200:
                    raise ValueError(f"redirect target answered HTTP {resp.status_code}")
                download.content_type = resp.headers.get("content-type", download.content_type)
                download.filename = (
                    filename_of(resp.headers.get("content-disposition")) or download.filename
                )
                await _copy_body(resp, download.write, limit)
        except httpx.HTTPError as exc:
            raise FederationError(origin, f"redirect fetch failed: {exc!r}") from exc

    async def _download_legacy(
        self, origin: str, media_id: str, download: _Download, limit: int
    ) -> None:
        """Servers without the v1.11 federation media endpoints."""
        client = self.server.federation.client
        async with client.stream(
            origin,
            f"/_matrix/media/v3/download/{q(origin)}/{q(media_id)}",
            query={"allow_remote": "false", "timeout_ms": REMOTE_UPLOAD_WAIT_MS},
            signed=False,
            timeout=self.server.settings.media.remote_timeout_seconds,
        ) as resp:
            if resp.status_code != 200:
                body = await _error_body(resp)
                self._raise_remote_error(origin, resp.status_code, body.get("errcode"))
            download.content_type = resp.headers.get("content-type")
            download.filename = filename_of(resp.headers.get("content-disposition"))
            await _copy_body(resp, download.write, limit)
