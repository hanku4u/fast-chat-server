"""Media across servers: serving ours over federation, fetching and keeping theirs."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from fast_chat_server.federation.multipart import boundary_of, content_type_header, read_media
from fast_chat_server.services.remote_media import check_redirect, remote_key
from fast_chat_server.storage.models import RemoteMedia
from fast_chat_server.testing.harness import MatrixTestClient, TestHomeserver
from tests.integration.conftest import ENG, SALES

PREFIX = "/chat"


async def upload(
    client: MatrixTestClient, data: bytes, content_type: str = "image/png", name: str = "a.png"
) -> str:
    resp = await client.http.post(
        f"{PREFIX}/_matrix/media/v3/upload",
        params={"filename": name},
        content=data,
        headers={"Authorization": f"Bearer {client.token}", "Content-Type": content_type},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["content_uri"]).rsplit("/", 1)[1]


async def download(
    client: MatrixTestClient, server_name: str, media_id: str, kind: str = "download"
) -> httpx.Response:
    return await client.http.get(
        f"{PREFIX}/_matrix/client/v1/media/{kind}/{server_name}/{media_id}",
        headers={"Authorization": f"Bearer {client.token}"},
    )


async def remote_row(hs: TestHomeserver, origin: str, media_id: str) -> RemoteMedia | None:
    async with hs.server.db.read() as session:
        return await session.get(RemoteMedia, (origin, media_id))


async def test_fetch_and_keep(servers: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    data = b"\x89PNG" + bytes(range(256)) * 400
    media_id = await upload(alice, data, name="roadmap.png")

    resp = await download(carol, ENG, media_id)
    assert resp.status_code == 200, resp.text
    assert resp.content == data
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["content-disposition"] == "inline; filename*=utf-8''roadmap.png"
    assert "sandbox" in resp.headers["content-security-policy"]

    row = await remote_row(sales, ENG, media_id)
    assert row is not None
    assert (row.size, row.upload_name, row.content_type) == (len(data), "roadmap.png", "image/png")
    assert await sales.server.media.store.get(remote_key(ENG, media_id)) is not None

    # Served from the copy: eng can be down.
    net.partition(ENG)
    again = await download(carol, ENG, media_id)
    assert again.status_code == 200 and again.content == data
    thumb = await download(carol, ENG, media_id, "thumbnail")
    assert thumb.status_code == 200 and thumb.content == data
    net.heal(ENG)


async def test_concurrent_requests_share_one_fetch(
    servers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    media_id = await upload(alice, b"shared" * 1000)

    remote = sales.server.media.remote
    real_fetch = remote._fetch
    calls = 0

    async def counting_fetch(origin: str, mid: str) -> RemoteMedia:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)  # let the other requests arrive
        return await real_fetch(origin, mid)

    monkeypatch.setattr(remote, "_fetch", counting_fetch)
    results = await asyncio.gather(*(download(carol, ENG, media_id) for _ in range(5)))
    assert [r.status_code for r in results] == [200] * 5
    assert calls == 1


async def test_federation_endpoint(servers: Any) -> None:
    _, eng, sales = servers
    alice = await eng.login("alice")
    admin = await eng.login("admin")
    media_id = await upload(alice, b"for sales", "text/plain", "notes.txt")
    path = f"/_matrix/federation/v1/media/download/{media_id}"

    # Unsigned: refused.
    assert (await alice.http.get(path)).status_code == 401

    # Signed by sales: the two-part body.
    client = sales.server.federation.client
    async with client.stream(ENG, path) as resp:
        assert resp.status_code == 200
        boundary = boundary_of(resp.headers["content-type"])
        assert boundary is not None
        out = bytearray()
        part = await read_media(resp.aiter_bytes(), boundary, out.extend, 10**6)
    assert part.metadata == {}
    assert bytes(out) == b"for sales"
    assert part.headers["content-type"] == "text/plain"
    assert part.headers["content-disposition"] == "inline; filename*=utf-8''notes.txt"

    async def status(media: str, kind: str = "download") -> int:
        async with client.stream(ENG, f"/_matrix/federation/v1/media/{kind}/{media}") as r:
            return r.status_code

    assert await status(media_id, "thumbnail") == 200
    assert await status("doesnotexist") == 404
    await admin.post(f"{PREFIX}/_fcs/admin/v1/media/{media_id}/quarantine", {})
    assert await status(media_id) == 404


async def test_copies_are_not_served_onwards(servers: Any) -> None:
    """eng keeps a copy of sales media but never serves it to other servers."""
    _, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    media_id = await upload(carol, b"sales only")
    assert (await download(alice, SALES, media_id)).status_code == 200  # eng has a copy now
    # Asking eng over federation for that ID: eng only serves its own uploads.
    async with sales.server.federation.client.stream(
        ENG, f"/_matrix/federation/v1/media/download/{media_id}"
    ) as resp:
        assert resp.status_code == 404


async def test_failures(servers: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    media_id = await upload(alice, b"x" * 100)

    assert (await download(carol, ENG, "doesnotexist")).status_code == 404

    net.partition(ENG)
    down = await download(carol, ENG, media_id)
    assert down.status_code == 502
    net.heal(ENG)
    # The failure is remembered for media.remote_retry_seconds...
    assert (await download(carol, ENG, media_id)).status_code == 502
    sales.server.media.remote._failures.clear()
    assert (await download(carol, ENG, media_id)).status_code == 200

    # Too large: nothing kept, nothing left behind.
    big = await upload(alice, b"y" * 100)
    sales.server.settings.media.remote_max_bytes = 50
    resp = await download(carol, ENG, big)
    assert resp.status_code == 502
    assert resp.json()["errcode"] == "M_TOO_LARGE"
    assert await remote_row(sales, ENG, big) is None
    assert list(sales.server.media.store.staging_dir.iterdir()) == []


async def test_fetching_can_be_turned_off(servers: Any) -> None:
    _, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    media_id = await upload(alice, b"local only")
    sales.server.settings.media.remote_fetch = False
    assert (await download(carol, ENG, media_id)).status_code == 404


async def test_legacy_download_never_fetches(servers: Any) -> None:
    """Servers falling back to /_matrix/media/v3/download send allow_remote=false."""
    _, eng, sales = servers
    carol = await sales.login("carol")
    media_id = await upload(carol, b"sales file")
    eng.server.settings.media.allow_unauthenticated_download = True
    path = f"{PREFIX}/_matrix/media/v3/download/{SALES}/{media_id}"
    no_fetch = await carol.http.get(path, params={"allow_remote": "false"})
    assert no_fetch.status_code == 404
    # carol's client talks to sales, so ask eng's app directly: eng has no copy yet.
    alice = await eng.login("alice")
    assert (await alice.http.get(path, params={"allow_remote": "false"})).status_code == 404
    assert (await alice.http.get(path)).status_code == 200


# --- other kinds of servers ------------------------------------------------------------


def _legacy_server() -> FastAPI:
    """A server from before spec v1.11: no federation media endpoints."""
    app = FastAPI()

    @app.get("/_matrix/federation/v1/media/download/{media_id}")
    async def v1(media_id: str) -> JSONResponse:
        return JSONResponse({"errcode": "M_UNRECOGNIZED", "error": "Unrecognized"}, 404)

    @app.get("/_matrix/media/v3/download/{server_name}/{media_id}")
    async def v3(server_name: str, media_id: str, request: Request) -> Response:
        assert request.query_params["allow_remote"] == "false"
        return Response(
            b"old server file",
            media_type="text/plain",
            headers={"Content-Disposition": 'attachment; filename="old.txt"'},
        )

    return app


def _redirecting_server(location: str) -> FastAPI:
    app = FastAPI()

    @app.get("/_matrix/federation/v1/media/download/{media_id}")
    async def v1(media_id: str) -> Response:
        boundary = "redirect0boundary"
        body = (
            f"--{boundary}\r\nContent-Type: application/json\r\n\r\n{{}}\r\n"
            f"--{boundary}\r\nLocation: {location}\r\n\r\n\r\n--{boundary}--\r\n"
        )
        return Response(body.encode(), media_type=content_type_header(boundary))

    return app


def _cdn() -> FastAPI:
    app = FastAPI()

    @app.get("/files/{name}")
    async def file(name: str) -> Response:
        return Response(
            b"from the cdn",
            media_type="image/webp",
            headers={"Content-Disposition": f'inline; filename="{name}"'},
        )

    return app


async def test_old_server_fallback(servers: Any) -> None:
    net, _, sales = servers
    net.transport.routes["legacy.example"] = httpx.ASGITransport(app=_legacy_server())
    carol = await sales.login("carol")
    resp = await download(carol, "legacy.example", "abc123")
    assert resp.status_code == 200
    assert resp.content == b"old server file"
    assert resp.headers["content-type"].startswith("text/plain")
    row = await remote_row(sales, "legacy.example", "abc123")
    assert row is not None and row.upload_name == "old.txt"


async def test_redirect(servers: Any) -> None:
    net, _, sales = servers
    net.transport.routes["cdn.example"] = httpx.ASGITransport(app=_cdn())
    net.transport.routes["redirects.example"] = httpx.ASGITransport(
        app=_redirecting_server("https://cdn.example/files/pic.webp")
    )
    net.transport.routes["sneaky.example"] = httpx.ASGITransport(
        app=_redirecting_server("https://127.0.0.1/admin")
    )
    carol = await sales.login("carol")
    resp = await download(carol, "redirects.example", "xyz")
    assert resp.status_code == 200
    assert resp.content == b"from the cdn"
    row = await remote_row(sales, "redirects.example", "xyz")
    assert row is not None and (row.content_type, row.upload_name) == ("image/webp", "pic.webp")

    # A redirect into the private network is refused.
    assert (await download(carol, "sneaky.example", "xyz")).status_code == 502


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn.example/x",
        "https://127.0.0.1/x",
        "https://10.1.2.3/x",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/x",
        "ftp://cdn.example/x",
        "https:///x",
    ],
)
def test_check_redirect_refuses(url: str) -> None:
    with pytest.raises(ValueError):
        check_redirect(url)


def test_check_redirect_allows() -> None:
    check_redirect("https://cdn.example/x")
    check_redirect("https://8.8.8.8/x")


async def test_large_file(servers: Any) -> None:
    """A file of many chunks crosses intact."""
    _, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    data = bytes(range(256)) * 4096  # 1 MiB
    media_id = await upload(alice, data, "application/octet-stream", "blob.bin")
    resp = await download(carol, ENG, media_id)
    assert resp.status_code == 200
    assert resp.content == data
    assert resp.headers["content-disposition"].startswith("attachment")
