"""Media on local disk (``media.backend = "local"``, the default)."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import anyio

from fast_chat_server.media_store.base import MediaStore, StoredFile, check_key

CHUNK_SIZE = 64 * 1024
# Inside the store so moving a finished upload into place is a rename. Three
# characters, so it never clashes with the two-character shard directories.
STAGING = "tmp"


class LocalStore(MediaStore):
    name = "local"

    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, key: str) -> Path:
        return self.root.joinpath(*check_key(key).split("/"))

    @property
    def staging_dir(self) -> Path:
        path = self.root / STAGING
        path.mkdir(parents=True, exist_ok=True)
        return path

    async def put(self, key: str, source: Path) -> None:
        target = self.path(key)

        def move() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            # A rename when source is on the same filesystem (the staging directory is).
            shutil.move(source, target)

        await asyncio.to_thread(move)

    async def get(self, key: str) -> StoredFile | None:
        path = self.path(key)
        try:
            size = (await anyio.Path(path).stat()).st_size
        except FileNotFoundError:
            return None

        async def chunks() -> AsyncIterator[bytes]:
            async with await anyio.open_file(path, "rb") as fh:
                while chunk := await fh.read(CHUNK_SIZE):
                    yield chunk

        return StoredFile(size=size, chunks=chunks, path=path)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self.path(key).unlink, missing_ok=True)

    async def list_keys(self) -> AsyncIterator[str]:
        files = await asyncio.to_thread(self._walk)
        for key in files:
            yield key

    def _walk(self) -> list[str]:
        if not self.root.is_dir():
            return []
        keys: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            rel = Path(dirpath).relative_to(self.root)
            if rel == Path("."):
                dirnames[:] = [d for d in dirnames if d != STAGING]
            keys.extend((rel / name).as_posix() for name in filenames)
        return keys
