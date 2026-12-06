"""Media storage through the ``MediaStore`` interface."""

from __future__ import annotations

from dataclasses import replace

import pytest

from fast_chat_server.media_store import StoredFile
from fast_chat_server.testing.harness import MatrixTestClient, TestHomeserver

PREFIX = "/chat"


async def upload(client: MatrixTestClient, data: bytes, content_type: str = "image/png") -> str:
    resp = await client.http.post(
        f"{PREFIX}/_matrix/media/v3/upload",
        params={"filename": "a.png"},
        content=data,
        headers={"Authorization": f"Bearer {client.token}", "Content-Type": content_type},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["content_uri"])


def download_url(mxc: str) -> str:
    server_name, media_id = mxc.removeprefix("mxc://").split("/")
    return f"{PREFIX}/_matrix/client/v1/media/download/{server_name}/{media_id}"


async def test_streamed_download(hs: TestHomeserver, monkeypatch: pytest.MonkeyPatch) -> None:
    """A store with no local path (S3) is streamed, with a Content-Length."""
    alice = await hs.login("alice")
    data = bytes(range(256)) * 1000
    mxc = await upload(alice, data)

    store = hs.server.media.store
    real_get = store.get

    async def without_path(key: str) -> StoredFile | None:
        stored = await real_get(key)
        return replace(stored, path=None) if stored is not None else None

    monkeypatch.setattr(store, "get", without_path)
    resp = await alice.http.get(
        download_url(mxc), headers={"Authorization": f"Bearer {alice.token}"}
    )
    assert resp.status_code == 200
    assert resp.content == data
    assert resp.headers["content-length"] == str(len(data))
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["content-disposition"].startswith("inline")
    assert "sandbox" in resp.headers["content-security-policy"]


async def test_missing_file_is_a_404(hs: TestHomeserver) -> None:
    """A row whose file is gone (deleted by hand, a failed migration) is a 404."""
    alice = await hs.login("alice")
    mxc = await upload(alice, b"gone soon")
    media_id = mxc.rsplit("/", 1)[1]
    await hs.server.media.delete_file(media_id)
    resp = await alice.http.get(
        download_url(mxc), headers={"Authorization": f"Bearer {alice.token}"}
    )
    assert resp.status_code == 404


async def test_failed_store_leaves_no_row(
    hs: TestHomeserver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If storing the file fails, no media row is written (the upload is a 500)."""
    alice = await hs.login("alice")

    async def broken_put(key: str, source: object) -> None:
        raise OSError("bucket unreachable")

    monkeypatch.setattr(hs.server.media.store, "put", broken_put)
    with pytest.raises(OSError):
        await upload(alice, b"never stored")
    listed = await hs.server.admin.list_media(100, 0, alice.user_id, None)
    assert listed["media"] == []
    staged = list(hs.server.media.store.staging_dir.iterdir())
    assert staged == []  # the received file was cleaned up
