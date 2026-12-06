"""What only the S3 store does: multipart uploads, the key prefix, presigned URLs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from fast_chat_server.media_store import s3 as s3_module
from fast_chat_server.media_store.s3 import S3Store
from fast_chat_server.settings import MediaSettings, S3Settings


@pytest.fixture
async def store(s3_settings: dict[str, Any], tmp_path: Path) -> AsyncIterator[S3Store]:
    backend = S3Store(S3Settings(**s3_settings), staging_dir=tmp_path)
    await backend.start()
    try:
        yield backend
    finally:
        await backend.close()


async def _read(store: S3Store, key: str) -> bytes:
    stored = await store.get(key)
    assert stored is not None
    return b"".join([c async for c in stored.chunks()])


async def test_multipart_upload(store: S3Store, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s3_module, "MULTIPART_THRESHOLD", 1024)
    monkeypatch.setattr(s3_module, "PART_SIZE", 5 * 1024 * 1024)  # S3's minimum
    data = bytes(range(256)) * (11 * 4096)  # 11 MiB: three parts
    path = store.staging_dir / "big.tmp"
    path.write_bytes(data)
    await store.put("Bi/Big", path)
    stored = await store.get("Bi/Big")
    assert stored is not None and stored.size == len(data)
    assert await _read(store, "Bi/Big") == data


async def test_failed_multipart_upload_is_aborted(
    store: S3Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(s3_module, "MULTIPART_THRESHOLD", 1024)
    monkeypatch.setattr(s3_module, "PART_SIZE", 5 * 1024 * 1024)
    client = await store._get_client()
    real_upload_part = client.upload_part
    calls = 0

    async def failing_upload_part(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("connection reset")
        return await real_upload_part(**kwargs)

    monkeypatch.setattr(client, "upload_part", failing_upload_part)
    path = store.staging_dir / "big.tmp"
    path.write_bytes(b"x" * (6 * 1024 * 1024))
    with pytest.raises(OSError):
        await store.put("Bi/Big", path)
    assert await store.get("Bi/Big") is None
    uploads = await client.list_multipart_uploads(Bucket=store.bucket)
    assert uploads.get("Uploads", []) == []


async def test_prefix(store: S3Store) -> None:
    path = store.staging_dir / "f.tmp"
    path.write_bytes(b"data")
    await store.put("Ab/one", path)
    client = await store._get_client()
    listed = await client.list_objects_v2(Bucket=store.bucket)
    assert [o["Key"] for o in listed["Contents"]] == ["media/Ab/one"]
    # Objects outside the prefix, or not valid keys, aren't ours.
    await client.put_object(Bucket=store.bucket, Key="other/thing", Body=b"x")
    await client.put_object(Bucket=store.bucket, Key="media/bad key", Body=b"x")
    assert [k async for k in store.list_keys()] == ["Ab/one"]


async def test_presigned_url(store: S3Store) -> None:
    path = store.staging_dir / "f.tmp"
    path.write_bytes(b"\x89PNG data")
    await store.put("Ab/pic", path)
    assert await store.download_url("Ab/pic", "image/png", "inline") is None  # off by default

    store.settings.redirect_downloads = True
    url = await store.download_url("Ab/pic", "image/png", "inline; filename*=utf-8''p.png")
    assert url is not None
    async with httpx.AsyncClient() as http:
        resp = await http.get(url)
    assert resp.status_code == 200
    assert resp.content == b"\x89PNG data"
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["content-disposition"] == "inline; filename*=utf-8''p.png"


def test_settings() -> None:
    with pytest.raises(ValueError, match="bucket"):
        MediaSettings(backend="s3")
    with pytest.raises(ValueError, match="prefix"):
        S3Settings(bucket="b", prefix="/media")
    settings = MediaSettings(backend="s3", s3=S3Settings(bucket="b"))
    assert settings.s3.redirect_downloads is False
