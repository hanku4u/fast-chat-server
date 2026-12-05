"""Local media repository (files on disk, metadata in the database).

Media IDs are random; files are stored by media ID. Thumbnails return the
original image in this prototype.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import AsyncIterable, AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from fast_chat_server.core.ids import random_string
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import Media

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

_MEDIA_ID = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


class MediaService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    @property
    def root(self) -> Path:
        return self.server.settings.media.store_path

    def _path(self, media_id: str) -> Path:
        return self.root / media_id[:2] / media_id

    def delete_file(self, media_id: str) -> None:
        if _MEDIA_ID.match(media_id):
            self._path(media_id).unlink(missing_ok=True)

    async def upload(
        self,
        user_id: str,
        data: bytes | AsyncIterable[bytes],
        content_type: str,
        filename: str | None,
    ) -> str:
        """Store an upload and return its ``mxc://`` URI.

        ``data`` may be streamed: it is written to a temporary file as it arrives,
        never held in memory whole. The file is moved into place only once its
        database row is committed, and deleted on any failure.
        """
        settings = self.server.settings.media
        quota = settings.max_bytes_per_user
        used = await self._bytes_used(user_id) if quota is not None else 0
        if quota is not None and used >= quota:
            raise MatrixError(413, ErrCode.TOO_LARGE, "Media storage quota exceeded")
        media_id = random_string(24)
        path = self._path(media_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{media_id}.{random_string(8)}.tmp")
        try:
            size, digest = await self._write(tmp, data, settings.max_upload_bytes)
            if quota is not None and used + size > quota:
                raise MatrixError(413, ErrCode.TOO_LARGE, "Media storage quota exceeded")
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
            os.replace(tmp, path)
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

    async def get(self, server_name: str, media_id: str) -> tuple[Media, Path]:
        if server_name != self.server.settings.server_name:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Remote media is not supported")
        if not _MEDIA_ID.match(media_id):
            raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
        async with self.server.db.read() as session:
            row = await session.get(Media, media_id)
        if row is None or row.quarantined:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
        path = self._path(media_id)
        if not path.exists():
            raise MatrixError(404, ErrCode.NOT_FOUND, "Media not found")
        return row, path


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data
