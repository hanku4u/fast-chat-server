"""The ``MediaStore`` interface."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

# One key segment: no separators, and never "." or ".." (checked separately).
_SEGMENT = re.compile(r"^[A-Za-z0-9._:\[\]=-]{1,255}$")


def check_key(key: str) -> str:
    """Return ``key`` if it is a safe relative key; raise ``ValueError`` otherwise.

    Keys come from media IDs and server names, which callers validate already; this
    is the last line of defence against path traversal in every backend.
    """
    parts = key.split("/")
    if not parts or any(p in (".", "..") or not _SEGMENT.match(p) for p in parts):
        raise ValueError(f"invalid media key: {key!r}")
    return key


@dataclass(frozen=True)
class StoredFile:
    """A stored file, ready to send.

    ``path`` is set when the file is on local disk, so the response can use
    ``FileResponse`` (sendfile, range requests). Otherwise read ``chunks()``, which
    must be consumed or closed: it may hold a network connection open.
    """

    size: int
    chunks: Callable[[], AsyncIterator[bytes]]
    path: Path | None = None


class MediaStore(ABC):
    """Storage for media files. Implementations must be safe to share between tasks."""

    name: str

    @property
    @abstractmethod
    def staging_dir(self) -> Path:
        """A local directory for files being received, before ``put``.

        Uploads are written here first so their size and hash are known before
        they are stored. On local disk it is inside the store, so ``put`` is a rename.
        """

    @abstractmethod
    async def put(self, key: str, source: Path) -> None:
        """Store the finished file ``source`` under ``key``. ``source`` is consumed:
        it may be moved, and the caller deletes it if it is still there."""

    @abstractmethod
    async def get(self, key: str) -> StoredFile | None:
        """The file under ``key``, or ``None`` if there is none."""

    @abstractmethod
    async def delete(self, key: str) -> None:
        """Delete the file under ``key``. No error if there is none."""

    @abstractmethod
    def list_keys(self) -> AsyncIterator[str]:
        """Every stored key, in no particular order (for maintenance commands)."""

    async def download_url(
        self, key: str, content_type: str, content_disposition: str
    ) -> str | None:
        """A URL clients can be redirected to instead of the server sending the file,
        or ``None`` to send it (the default)."""
        return None

    async def start(self) -> None:  # noqa: B027 - optional hook
        """Open connections. Called once when the server starts."""

    async def close(self) -> None:  # noqa: B027 - optional hook
        """Release connections. Called once when the server stops."""
