"""The federation media ``multipart/mixed`` reader and writer."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable

import pytest

from fast_chat_server.federation.multipart import (
    MultipartError,
    TooLarge,
    boundary_of,
    filename_of,
    read_media,
    write_media,
)


async def _chunks(parts: Iterable[bytes]) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def _split(data: bytes, size: int) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


async def _body(media: bytes, headers: dict[str, str], boundary: str = "b0und") -> bytes:
    return b"".join([c async for c in write_media(boundary, headers, _chunks([media]))])


async def _read(body: bytes, chunk: int, max_bytes: int = 10**9) -> tuple[bytes, dict[str, str]]:
    out = bytearray()
    part = await read_media(_chunks(_split(body, chunk)), "b0und", out.extend, max_bytes)
    assert part.size == len(out)
    return bytes(out), part.headers


@pytest.mark.parametrize("chunk", [1, 3, 7, 64, 100_000])
async def test_round_trip(chunk: int) -> None:
    # Media containing CRLFs and things that look like the delimiter.
    media = b"\x89PNG\r\n--b0un\r\n--b0unX" + bytes(range(256)) * 10 + b"\r\n"
    headers = {"Content-Type": "image/png", "Content-Disposition": "inline; filename=a.png"}
    body = await _body(media, headers)
    got, got_headers = await _read(body, chunk)
    assert got == media
    assert got_headers == {
        "content-type": "image/png",
        "content-disposition": "inline; filename=a.png",
    }


async def test_empty_media() -> None:
    got, _ = await _read(await _body(b"", {"Content-Type": "text/plain"}), 5)
    assert got == b""


async def test_synapse_style_body() -> None:
    """A preamble-free body with its own spacing, as other servers send it."""
    body = (
        b"--b0und\r\nContent-Type: application/json\r\n\r\n{}\r\n"
        b"--b0und\r\nContent-Type: text/plain\r\n"
        b"Content-Disposition: inline; filename*=utf-8''r%C3%A9sum%C3%A9.txt\r\n\r\n"
        b"hello\r\n--b0und--\r\n"
    )
    got, headers = await _read(body, 4)
    assert got == b"hello"
    assert filename_of(headers["content-disposition"]) == "résumé.txt"


async def test_redirect() -> None:
    body = (
        b"--b0und\r\nContent-Type: application/json\r\n\r\n{}\r\n"
        b"--b0und\r\nLocation: https://cdn.example/abc\r\n\r\n\r\n--b0und--\r\n"
    )
    out = bytearray()
    part = await read_media(_chunks([body]), "b0und", out.extend, 100)
    assert part.location == "https://cdn.example/abc"
    assert out == b""


async def test_too_large() -> None:
    body = await _body(b"x" * 1000, {"Content-Type": "text/plain"})
    with pytest.raises(TooLarge):
        await _read(body, 50, max_bytes=999)
    got, _ = await _read(body, 50, max_bytes=1000)
    assert len(got) == 1000


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"--b0und\r\nContent-Type: application/json\r\n\r\n{}",  # ends early
        b"--b0und\r\n\r\nnot json\r\n--b0und\r\n\r\nx\r\n--b0und--",
        b"--b0und\r\n\r\n[]\r\n--b0und\r\n\r\nx\r\n--b0und--",  # not an object
        b"--b0und\r\n\r\n{}\r\n--b0und--\r\n",  # only one part
        b"--b0und\r\n\r\n{}\r\n--b0und\r\nbad header\r\n\r\nx\r\n--b0und--",
        b"--b0und\r\n\r\n{}\r\n--b0und\r\n\r\nno closing delimiter",
    ],
)
async def test_malformed(body: bytes) -> None:
    with pytest.raises(MultipartError):
        await _read(body, 3)


def test_boundary_of() -> None:
    assert boundary_of("multipart/mixed; boundary=abc") == "abc"
    assert boundary_of('Multipart/Mixed; boundary="a b"') == "a b"
    assert boundary_of("image/png") is None
    assert boundary_of("multipart/mixed") is None
    assert boundary_of(None) is None


def test_filename_of() -> None:
    assert filename_of('attachment; filename="report.pdf"') == "report.pdf"
    assert filename_of("inline") is None
    assert filename_of(None) is None
