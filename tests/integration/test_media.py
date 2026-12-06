"""Media storage through the ``MediaStore`` interface."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from fast_chat_server.media_store import StoredFile
from fast_chat_server.testing.harness import FederationNetwork, MatrixTestClient, TestHomeserver
from tests.integration.conftest import ENG, SALES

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


# --- the S3 backend -------------------------------------------------------------------


async def _bucket_keys(hs: TestHomeserver) -> list[str]:
    return sorted([key async for key in hs.server.media.store.list_keys()])


async def test_s3_backend(tmp_path: Path, s3_settings: dict[str, Any]) -> None:
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s3.db",
        media={"backend": "s3", "s3": s3_settings},
    ) as hs:
        assert hs.server.media.store.name == "s3"
        alice = await hs.login("alice")
        admin = await hs.login("admin")
        data = bytes(range(256)) * 300
        mxc = await upload(alice, data)
        media_id = mxc.rsplit("/", 1)[1]
        assert await _bucket_keys(hs) == [f"{media_id[:2]}/{media_id}"]

        resp = await alice.http.get(
            download_url(mxc), headers={"Authorization": f"Bearer {alice.token}"}
        )
        assert resp.status_code == 200
        assert resp.content == data
        assert resp.headers["content-length"] == str(len(data))
        assert "sandbox" in resp.headers["content-security-policy"]

        await admin.request("DELETE", f"{PREFIX}/_fcs/admin/v1/media/{media_id}")
        assert await _bucket_keys(hs) == []


async def test_s3_redirect_downloads(tmp_path: Path, s3_settings: dict[str, Any]) -> None:
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s3.db",
        media={"backend": "s3", "s3": {**s3_settings, "redirect_downloads": True}},
    ) as hs:
        alice = await hs.login("alice")
        mxc = await upload(alice, b"\x89PNG redirected")
        resp = await alice.http.get(
            download_url(mxc), headers={"Authorization": f"Bearer {alice.token}"}
        )
        assert resp.status_code == 307
        assert resp.headers["cache-control"] == "no-store"
        async with httpx.AsyncClient() as http:
            target = await http.get(resp.headers["location"])
        assert target.content == b"\x89PNG redirected"
        assert target.headers["content-type"] == "image/png"
        assert target.headers["content-disposition"] == "inline; filename*=utf-8''a.png"
        # Still a 404 for unknown media, without a redirect.
        missing = await alice.http.get(
            download_url(f"mxc://{hs.server_name}/nothing"),
            headers={"Authorization": f"Bearer {alice.token}"},
        )
        assert missing.status_code == 404


async def test_remote_copies_in_s3(tmp_path: Path, s3_settings: dict[str, Any]) -> None:
    """A server on S3 keeps other servers' media in its bucket under remote/."""
    net = FederationNetwork()
    eng = net.homeserver(ENG, database_url=f"sqlite+aiosqlite:///{tmp_path}/eng.db")
    sales = net.homeserver(
        SALES,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/sales.db",
        auth={"gitlab": {"allowed_groups": ["sales", "eng"]}},
        media={"backend": "s3", "s3": s3_settings},
    )
    async with eng, sales:
        alice = await eng.login("alice")
        carol = await sales.login("carol")
        mxc = await upload(alice, b"from eng")
        media_id = mxc.rsplit("/", 1)[1]
        resp = await carol.http.get(
            download_url(mxc), headers={"Authorization": f"Bearer {carol.token}"}
        )
        assert resp.status_code == 200 and resp.content == b"from eng"
        assert await _bucket_keys(sales) == [f"remote/{ENG}/{media_id[:2]}/{media_id}"]


def test_cli_copy_from_local_and_check(
    tmp_path: Path,
    s3_settings: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Moving a server from local disk to S3 with ``fcs media``."""
    import asyncio

    from fast_chat_server.cli import main

    db_url = f"sqlite+aiosqlite:///{tmp_path}/cli.db"
    media_dir = tmp_path / "media"

    async def setup() -> tuple[str, list[str]]:
        async with TestHomeserver(database_url=db_url, media={"store_path": str(media_dir)}) as hs:
            alice = await hs.login("alice")
            ids = [(await upload(alice, data)).rsplit("/", 1)[1] for data in (b"one", b"two")]
            return hs.server_name, ids

    server_name, ids = asyncio.run(setup())
    env = {
        "FCS_SERVER_NAME": server_name,
        "FCS_DATABASE_URL": db_url,
        "FCS_MEDIA__STORE_PATH": str(media_dir),
        "FCS_MEDIA__BACKEND": "s3",
        "FCS_MEDIA__S3__BUCKET": s3_settings["bucket"],
        "FCS_MEDIA__S3__PREFIX": s3_settings["prefix"],
        "FCS_MEDIA__S3__REGION": s3_settings["region"],
        "FCS_MEDIA__S3__ENDPOINT_URL": s3_settings["endpoint_url"],
        "FCS_MEDIA__S3__FORCE_PATH_STYLE": "true",
        "FCS_MEDIA__S3__ACCESS_KEY_ID": s3_settings["access_key_id"],
        "FCS_MEDIA__S3__SECRET_ACCESS_KEY": s3_settings["secret_access_key"],
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert main(["media", "check"]) == 1
    assert "2 rows with no file" in capsys.readouterr().out

    assert main(["media", "copy-from-local"]) == 0
    assert "copied 2 files to s3, skipped 0" in capsys.readouterr().out
    assert all((media_dir / i[:2] / i).exists() for i in ids)  # the originals stay
    assert main(["media", "copy-from-local"]) == 0
    assert "copied 0 files to s3, skipped 2" in capsys.readouterr().out

    assert main(["media", "check"]) == 0
    assert "everything matches" in capsys.readouterr().out

    # Downloads now come from S3.
    async def download_all() -> list[bytes]:
        async with TestHomeserver(
            database_url=db_url, media={"backend": "s3", "s3": s3_settings}
        ) as hs:
            alice = await hs.login("alice")
            out = []
            for media_id in ids:
                resp = await alice.http.get(
                    download_url(f"mxc://{hs.server_name}/{media_id}"),
                    headers={"Authorization": f"Bearer {alice.token}"},
                )
                out.append(resp.content)
            return out

    assert asyncio.run(download_all()) == [b"one", b"two"]

    monkeypatch.setenv("FCS_MEDIA__BACKEND", "local")
    assert main(["media", "copy-from-local"]) == 1


def test_cli_purge_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio

    from fast_chat_server.cli import main
    from fast_chat_server.services.remote_media import remote_key
    from fast_chat_server.services.util import now_ms
    from fast_chat_server.storage.models import RemoteMedia

    db_url = f"sqlite+aiosqlite:///{tmp_path}/cli.db"
    media_dir = tmp_path / "media"
    day = 24 * 3600 * 1000

    async def setup() -> str:
        async with TestHomeserver(database_url=db_url, media={"store_path": str(media_dir)}) as hs:
            store = hs.server.media.store
            async with hs.server.transaction() as session:
                for media_id, age_days in (("oldcopy", 45), ("newcopy", 5)):
                    staged = store.staging_dir / "f.tmp"
                    staged.write_bytes(b"12345")
                    await store.put(remote_key("other.example", media_id), staged)
                    session.add(
                        RemoteMedia(
                            origin="other.example",
                            media_id=media_id,
                            content_type="text/plain",
                            upload_name=None,
                            size=5,
                            sha256="",
                            fetched_ts=now_ms(),
                            last_access_ts=now_ms() - age_days * day,
                            quarantined=False,
                        )
                    )
            return hs.server_name

    server_name = asyncio.run(setup())
    monkeypatch.setenv("FCS_SERVER_NAME", server_name)
    monkeypatch.setenv("FCS_DATABASE_URL", db_url)
    monkeypatch.setenv("FCS_MEDIA__STORE_PATH", str(media_dir))

    assert main(["media", "purge-remote"]) == 0  # the default: 30 days
    assert "removed 1 copies of other servers' media (5 bytes) not viewed for 30 days" in (
        capsys.readouterr().out
    )
    assert not (media_dir / "remote" / "other.example" / "ol" / "oldcopy").exists()
    assert (media_dir / "remote" / "other.example" / "ne" / "newcopy").exists()

    assert main(["media", "purge-remote", "--older-than-days", "1"]) == 0
    assert "removed 1 copies" in capsys.readouterr().out
    assert main(["media", "check"]) == 0

    monkeypatch.setenv("FCS_MEDIA__REMOTE_CACHE_DAYS", "0")
    assert main(["media", "purge-remote"]) == 0
    assert "keep forever" in capsys.readouterr().err
