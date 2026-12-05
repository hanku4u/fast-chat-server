"""Local media repository (files on disk, metadata in the database).

Media IDs are random; files are stored by media ID. Thumbnails return the
original image in this prototype.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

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
        self, user_id: str, data: bytes, content_type: str, filename: str | None
    ) -> str:
        if len(data) > self.server.settings.media.max_upload_bytes:
            raise MatrixError(413, ErrCode.TOO_LARGE, "Upload is too large")
        media_id = random_string(24)
        path = self._path(media_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        async with self.server.transaction() as session:
            session.add(
                Media(
                    media_id=media_id,
                    content_type=content_type or "application/octet-stream",
                    upload_name=filename,
                    size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    user_id=user_id,
                    created_ts=now_ms(),
                    quarantined=False,
                )
            )
        return f"mxc://{self.server.settings.server_name}/{media_id}"

    async def get(self, server_name: str, media_id: str) -> tuple[Media, Path]:
        if server_name != self.server.settings.server_name:
            raise MatrixError(404, ErrCode.NOT_FOUND, "Remote media needs federation (Phase 2)")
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
