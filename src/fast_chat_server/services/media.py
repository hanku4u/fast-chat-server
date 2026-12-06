"""Local media repository: files in a ``MediaStore``, metadata in the database.

Media IDs are random; a file's store key is ``<first two characters>/<media ID>``.
Thumbnails return the original image.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import AsyncIterable, AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from fast_chat_server.core.ids import random_string
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.media_store import LocalStore, MediaStore, StoredFile
from fast_chat_server.services.remote_media import RemoteMediaService, remote_key
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import Media, RemoteMedia

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer
    from fast_chat_server.settings import MediaSettings

logger = logging.getLogger(__name__)

MEDIA_ID = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


def local_key(media_id: str) -> str:
    """The store key of a local upload: sharded by its first two characters."""
    return f"{media_id[:2]}/{media_id}"


def create_store(settings: MediaSettings) -> MediaStore:
    """The store ``media.backend`` names."""
    if settings.backend == "s3":
        from fast_chat_server.media_store.s3 import S3Store

        return S3Store(settings.s3)
    return LocalStore(settings.store_path)


class MediaService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._store: MediaStore | None = None
        self.remote = RemoteMediaService(server)

    @property
    def store(self) -> MediaStore:
        if self._store is None:
            self._store = create_store(self.server.settings.media)
        return self._store

    async def start(self) -> None:
        await self.store.start()
        await self.remote.start()

    async def stop(self) -> None:
        await self.remote.stop()
        if self._store is not None:
            await self._store.close()
            self._store = None

    def key_for(self, server_name: str, media_id: str) -> str:
        """The store key of a file: an upload of ours, or a copy of another server's."""
        if server_name == self.server.settings.server_name:
            return local_key(media_id)
        return remote_key(server_name, media_id)

    async def delete_file(self, media_id: str) -> None:
        if MEDIA_ID.match(media_id):
            await self.store.delete(local_key(media_id))

    async def upload(
        self,
        user_id: str,
        data: bytes | AsyncIterable[bytes],
        content_type: str,
        filename: str | None,
    ) -> str:
        """Store an upload and return its ``mxc://`` URI.

        ``data`` may be streamed: it is written to a temporary file as it arrives,
        never held in memory whole. The file is stored before its database row is
        committed, so a row always has a file; if the commit fails the stored file
        is deleted again.
        """
        settings = self.server.settings.media
        quota = settings.max_bytes_per_user
        used = await self._bytes_used(user_id) if quota is not None else 0
        if quota is not None and used >= quota:
            raise MatrixError(413, ErrCode.TOO_LARGE, "Media storage quota exceeded")
        media_id = random_string(24)
        key = local_key(media_id)
        store = self.store
        tmp = store.staging_dir / f"{media_id}.{random_string(8)}.tmp"
        try:
            size, digest = await self._write(tmp, data, settings.max_upload_bytes)
            if quota is not None and used + size > quota:
                raise MatrixError(413, ErrCode.TOO_LARGE, "Media storage quota exceeded")
            await store.put(key, tmp)
            try:
                async with self.server.transaction() as session:
                    session.add(
                        Media(
                            media_id=media_id,
                            content_type=content_type or "application/octet-stream",
                            upload_name=filename,
                            size=size,
                            sha256=digest,
                            user_id=user_id,
                            created_ts=now_ms(),
                            quarantined=False,
                        )
                    )
            except BaseException:
                try:
                    await store.delete(key)
                except Exception:
                    logger.exception("couldn't delete %s after a failed upload", key)
                raise
        finally:
            tmp.unlink(missing_ok=True)
        return f"mxc://{self.server.settings.server_name}/{media_id}"

    @staticmethod
    async def _write(
        tmp: Path, data: bytes | AsyncIterable[bytes], max_bytes: int
    ) -> tuple[int, str]:
        """Write ``data`` to ``tmp``; return its size and SHA-256. 413 past ``max_bytes``."""
        sha = hashlib.sha256()
        size = 0
        with tmp.open("wb") as fh:
            chunks: AsyncIterable[bytes] = _once(data) if isinstance(data, bytes) else data
            async for chunk in chunks:
                size += len(chunk)
                if size > max_bytes:
                    raise MatrixError(413, ErrCode.TOO_LARGE, "Upload is too large")
                sha.update(chunk)
                fh.write(chunk)
        return size, sha.hexdigest()

    async def _bytes_used(self, user_id: str) -> int:
        async with self.server.db.read() as session:
            total = await session.scalar(
                select(func.coalesce(func.sum(Media.size), 0)).where(Media.user_id == user_id)
            )
        return int(total or 0)

    async def get(
        self, server_name: str, media_id: str, *, allow_remote: bool = True
    ) -> tuple[Media | RemoteMedia, StoredFile]:
        """A file to serve: ours, or another server's (fetched over federation the
        first time, unless ``allow_remote`` is false)."""
        if not MEDIA_ID.match(media_id):
            raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
        if server_name != self.server.settings.server_name:
            return await self.remote.get(server_name, media_id, allow_fetch=allow_remote)
        return await self.get_local(media_id)

    async def get_local(self, media_id: str) -> tuple[Media, StoredFile]:
        """One of this server's uploads (never another server's copy)."""
        if not MEDIA_ID.match(media_id):
            raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
        async with self.server.db.read() as session:
            row = await session.get(Media, media_id)
        if row is None or row.quarantined:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
        stored = await self.store.get(local_key(media_id))
        if stored is None:
            logger.warning("media %s has a database row but no stored file", media_id)
            raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
        return row, stored


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data
