"""The ``multipart/mixed`` body of federation media responses (spec v1.11+).

``GET /_matrix/federation/v1/media/download/{mediaId}`` answers with exactly two
parts: a JSON object (metadata, currently always ``{}``), then either the media
with its own ``Content-Type`` and ``Content-Disposition``, or a ``Location`` header
saying where to download it.

``write_media`` produces that body as a stream. ``read_media`` parses it as it
arrives, writing the media through a callback so a large file never sits in memory.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import dataclass
from email.message import Message
from typing import Any

# Part headers and the JSON part are small; anything bigger is a broken response.
MAX_HEADER_BYTES = 16 * 1024
MAX_JSON_BYTES = 64 * 1024


class MultipartError(ValueError):
    """The body isn't the two-part ``multipart/mixed`` the spec describes."""


class TooLarge(MultipartError):
    pass


@dataclass
class MediaPart:
    metadata: dict[str, Any]
    headers: dict[str, str]  # the media part's headers, lowercase names
    size: int = 0  # bytes written (0 when the part is a redirect)

    @property
    def location(self) -> str | None:
        return self.headers.get("location")


def new_boundary() -> str:
    return secrets.token_hex(16)


def content_type_header(boundary: str) -> str:
    return f"multipart/mixed; boundary={boundary}"


def boundary_of(content_type: str | None) -> str | None:
    """The boundary of a ``multipart/mixed`` Content-Type, else ``None``."""
    if not content_type:
        return None
    msg = Message()
    msg["content-type"] = content_type
    if msg.get_content_type() != "multipart/mixed":
        return None
    boundary = msg.get_param("boundary")
    return boundary if isinstance(boundary, str) and boundary else None


def filename_of(content_disposition: str | None) -> str | None:
    """The file name in a Content-Disposition (``filename*`` or ``filename``)."""
    if not content_disposition:
        return None
    msg = Message()
    msg["content-disposition"] = content_disposition
    name = msg.get_filename()
    return name or None


async def write_media(
    boundary: str, headers: dict[str, str], chunks: AsyncIterable[bytes]
) -> AsyncIterator[bytes]:
    """The response body: ``{}`` metadata, then the media with ``headers``."""
    head = [f"--{boundary}", "Content-Type: application/json", "", "{}", f"--{boundary}"]
    head += [f"{name}: {value}" for name, value in headers.items()]
    yield ("\r\n".join(head) + "\r\n\r\n").encode("utf-8")
    async for chunk in chunks:
        yield chunk
    yield f"\r\n--{boundary}--\r\n".encode()


class _Buffer:
    def __init__(self, chunks: AsyncIterable[bytes]) -> None:
        self._chunks = chunks.__aiter__()
        self.data = b""

    async def fill(self) -> bool:
        try:
            self.data += await anext(self._chunks)
        except StopAsyncIteration:
            return False
        return True

    async def until(self, marker: bytes, limit: int) -> bytes:
        """Everything up to ``marker`` (which is consumed too)."""
        while (i := self.data.find(marker)) < 0:
            if len(self.data) > limit:
                raise MultipartError("part too long")
            if not await self.fill():
                raise MultipartError("body ended early")
        out, self.data = self.data[:i], self.data[i + len(marker) :]
        if len(out) > limit:
            raise MultipartError("part too long")
        return out

    async def headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        total = 0
        while line := await self.until(b"\r\n", MAX_HEADER_BYTES):
            total += len(line)
            if total > MAX_HEADER_BYTES:
                raise MultipartError("part headers too long")
            name, sep, value = line.decode("latin-1").partition(":")
            if not sep:
                raise MultipartError("malformed part header")
            headers[name.strip().lower()] = value.strip()
        return headers


async def read_media(
    chunks: AsyncIterable[bytes],
    boundary: str,
    write: Callable[[bytes], None],
    max_bytes: int,
) -> MediaPart:
    """Parse a federation media body, passing the media's bytes to ``write``.

    Raises ``TooLarge`` past ``max_bytes`` and ``MultipartError`` when the body is
    malformed or ends early. When the media part is a redirect, nothing is written
    and the rest of the body is not read.
    """
    delimiter = b"--" + boundary.encode("latin-1")
    buf = _Buffer(chunks)
    await buf.until(delimiter, MAX_HEADER_BYTES)  # preamble
    await buf.until(b"\r\n", MAX_HEADER_BYTES)  # rest of the delimiter line
    await buf.headers()
    raw = await buf.until(b"\r\n" + delimiter, MAX_JSON_BYTES)
    try:
        metadata = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise MultipartError("metadata part is not JSON") from None
    if not isinstance(metadata, dict):
        raise MultipartError("metadata part is not a JSON object")
    if (await buf.until(b"\r\n", MAX_HEADER_BYTES)).startswith(b"--"):
        raise MultipartError("no media part")
    part = MediaPart(metadata=metadata, headers=await buf.headers())
    if part.location:
        return part

    end = b"\r\n" + delimiter
    keep = len(end) - 1  # the end may be split across chunks

    def emit(data: bytes) -> None:
        part.size += len(data)
        if part.size > max_bytes:
            raise TooLarge("media is too large")
        write(data)

    while (i := buf.data.find(end)) < 0:
        if len(buf.data) > keep:
            emit(buf.data[:-keep])
            buf.data = buf.data[-keep:]
        if not await buf.fill():
            raise MultipartError("body ended before the closing delimiter")
    emit(buf.data[:i])
    return part
