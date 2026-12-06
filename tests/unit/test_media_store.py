"""The ``MediaStore`` backends. Every backend must pass the same tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from fast_chat_server.media_store import LocalStore, MediaStore, check_key


@pytest.fixture(params=["local", "s3"])
async def store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[MediaStore]:
    backend: MediaStore
    if request.param == "s3":
        from fast_chat_server.media_store.s3 import S3Store
        from fast_chat_server.settings import S3Settings

        settings = request.getfixturevalue("s3_settings")
        backend = S3Store(S3Settings(**settings), staging_dir=tmp_path / "staging")
    else:
        backend = LocalStore(tmp_path / "media")
    await backend.start()
    try:
        yield backend
    finally:
        await backend.close()


async def _staged(store: MediaStore, data: bytes, name: str = "upload.tmp") -> Path:
    path = store.staging_dir / name
    path.write_bytes(data)
    return path


async def _read(store: MediaStore, key: str) -> bytes:
    stored = await store.get(key)
    assert stored is not None
    return b"".join([chunk async for chunk in stored.chunks()])


async def test_round_trip(store: MediaStore) -> None:
    data = b"x" * 200_000  # more than one chunk
    await store.put("Ab/AbCdEf", await _staged(store, data))
    stored = await store.get("Ab/AbCdEf")
    assert stored is not None
    assert stored.size == len(data)
    assert await _read(store, "Ab/AbCdEf") == data

    await store.delete("Ab/AbCdEf")
    assert await store.get("Ab/AbCdEf") is None


async def test_missing(store: MediaStore) -> None:
    assert await store.get("Zz/nothing") is None
    await store.delete("Zz/nothing")  # no error


async def test_put_replaces(store: MediaStore) -> None:
    await store.put("Ab/one", await _staged(store, b"first"))
    await store.put("Ab/one", await _staged(store, b"second"))
    assert await _read(store, "Ab/one") == b"second"


async def test_keys(store: MediaStore) -> None:
    await store.put("Ab/one", await _staged(store, b"1"))
    await store.put("remote/sales.example:8448/Cd/two", await _staged(store, b"2"))
    # A file being received isn't a stored file.
    await _staged(store, b"partial", "in-progress.tmp")
    assert sorted([key async for key in store.list_keys()]) == [
        "Ab/one",
        "remote/sales.example:8448/Cd/two",
    ]


@pytest.mark.parametrize(
    "key",
    ["", "/abs", "a//b", "..", "Ab/../../etc/passwd", "./x", "a/b/", "a\\b", "a b", "é"],
)
def test_bad_keys(key: str) -> None:
    with pytest.raises(ValueError):
        check_key(key)


async def test_store_rejects_bad_keys(store: MediaStore) -> None:
    with pytest.raises(ValueError):
        await store.get("../outside")


async def test_local_paths(tmp_path: Path) -> None:
    store = LocalStore(tmp_path)
    assert store.path("Ab/AbCdEf") == tmp_path / "Ab" / "AbCdEf"
    stored_path = store.staging_dir / "f.tmp"
    stored_path.write_bytes(b"data")
    await store.put("Ab/AbCdEf", stored_path)
    assert not stored_path.exists()  # moved, not copied
    stored = await store.get("Ab/AbCdEf")
    assert stored is not None and stored.path == tmp_path / "Ab" / "AbCdEf"
