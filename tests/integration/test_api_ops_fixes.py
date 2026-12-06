"""Regression tests for ops, media and API bugs #37-#48."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from fast_chat_server import MatrixServer
from fast_chat_server.cli import main
from fast_chat_server.settings import Settings
from fast_chat_server.testing.harness import PREFIX, MatrixTestError, TestHomeserver
from tests.integration.conftest import ENG
from tests.integration.test_federation import joined_pair

REPO = Path(__file__).resolve().parents[2]


async def status_of(coro: Any) -> int:
    try:
        await coro
    except AssertionError as exc:
        return int(getattr(exc, "status", 0))
    except MatrixTestError as exc:
        return exc.status
    return 200


def test_docker_image_keeps_sqlite_in_data() -> None:
    """#37: the image's default database is in the writable /data volume."""
    dockerfile = (REPO / "Dockerfile").read_text()
    assert "FCS_DATABASE_URL=sqlite+aiosqlite:////data/fcs.db" in dockerfile


def test_run_has_no_workers_option(capsys: pytest.CaptureFixture[str]) -> None:
    """#38: the ignored --workers option is gone (several workers aren't safe yet)."""
    with pytest.raises(SystemExit) as info:
        main(["run", "--workers", "2"])
    assert info.value.code == 2
    assert "--workers" in capsys.readouterr().err


async def test_failed_startup_closes_what_it_opened(tmp_path: Path) -> None:
    """#39: when startup fails part-way (Redis unreachable), the database, bus and
    HTTP client are closed."""
    settings = Settings(
        server_name="x.example",
        database_url=f"sqlite+aiosqlite:///{tmp_path}/x.db",
        redis_url="redis://127.0.0.1:1/0",
    )
    server = MatrixServer(settings)
    with pytest.raises(Exception):  # noqa: B017 - the connection error
        await server.startup()
    assert not server.started
    assert server._bus is None and server._http is None and server._notifier is None


async def test_agents_can_be_registered_after_install(tmp_path: Path) -> None:
    """#40: matrix.agents may be first used after install(), before startup."""
    pytest.importorskip("pydantic_ai")
    from pydantic_ai.models.test import TestModel

    from fast_chat_server.agents import MatrixAgent

    host = FastAPI()
    matrix = MatrixServer(
        Settings(server_name="x.example", database_url=f"sqlite+aiosqlite:///{tmp_path}/x.db")
    )
    matrix.install(host)
    matrix.agents.register(MatrixAgent(localpart="helper", model=TestModel()))
    async with matrix.lifespan():
        assert matrix.agents.agents
        transport = httpx.ASGITransport(app=host)
        async with httpx.AsyncClient(transport=transport, base_url="http://x") as client:
            resp = await client.get("/_fcs/v1/agents")
        assert resp.status_code == 401  # the route exists; it needs a token
    started = MatrixServer(
        Settings(server_name="y.example", database_url=f"sqlite+aiosqlite:///{tmp_path}/y.db")
    )
    async with started.lifespan():
        with pytest.raises(RuntimeError, match="before the host app starts"):
            _ = started.agents


async def test_failed_upload_leaves_no_file(hs: TestHomeserver, monkeypatch: Any) -> None:
    """#41: if storing the media row fails, the file is removed."""
    alice = await hs.login("alice")
    import fast_chat_server.services.media as media

    def broken_now() -> int:
        raise RuntimeError("database down")

    monkeypatch.setattr(media, "now_ms", broken_now)
    with pytest.raises(Exception):  # noqa: B017 - the 500
        await alice.http.post(
            f"{PREFIX}/_matrix/media/v3/upload",
            content=b"hello",
            headers={"Authorization": f"Bearer {alice.token}", "Content-Type": "text/plain"},
        )
    root = hs.server.settings.media.store_path
    files = [p for p in root.rglob("*") if p.is_file()] if root.exists() else []
    assert files == []


async def test_media_quota(tmp_path: Path) -> None:
    """#41: an optional per-user quota."""
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/q.db",
        media={"store_path": str(tmp_path / "media"), "max_bytes_per_user": 10},
    ) as hs:
        alice = await hs.login("alice")

        async def upload(data: bytes) -> int:
            resp = await alice.http.post(
                f"{PREFIX}/_matrix/media/v3/upload",
                content=data,
                headers={"Authorization": f"Bearer {alice.token}"},
            )
            return resp.status_code

        assert await upload(b"123456") == 200
        assert await upload(b"123456") == 413  # 12 bytes > 10
        assert await upload(b"1234") == 200
        assert await upload(b"1") == 413
        files = [p for p in (tmp_path / "media").rglob("*") if p.is_file()]
        assert len(files) == 2


async def test_malformed_input_is_a_400(hs: TestHomeserver, monkeypatch: Any) -> None:
    """#42: bad values are Matrix errors, not 500s."""
    alice = await hs.login("alice")
    room = await alice.create_room()
    typing = f"/v3/rooms/{room}/typing/{alice.user_id}"
    assert await status_of(alice.put(typing, {"typing": True, "timeout": "soon"})) == 400
    assert (
        await status_of(alice.post("/v3/user_directory/search", {"search_term": "a", "limit": "x"}))
        == 400
    )
    assert await status_of(alice.post("/v3/publicRooms", {"limit": "x"})) == 400
    assert await status_of(alice.post("/v3/createRoom", {"initial_state": [{}]})) == 400
    assert await status_of(alice.post("/v3/createRoom", {"initial_state": "x"})) == 400
    resp = await alice.http.post(
        f"{PREFIX}/_matrix/media/v3/upload",
        content=b"x",
        headers={"Authorization": f"Bearer {alice.token}", "Content-Length": "abc"},
    )
    assert resp.status_code == 400

    # A token response from GitLab without an id_token.
    http = hs.server.http
    real_post = http.post

    async def no_id_token(url: Any, *args: Any, **kw: Any) -> httpx.Response:
        if str(url).endswith("/token"):
            return httpx.Response(200, json={"access_token": "x"})
        return await real_post(url, *args, **kw)

    monkeypatch.setattr(http, "post", no_id_token)
    with pytest.raises(MatrixTestError) as info:
        await hs.sso_login_token("alice")
    assert info.value.status == 502


async def test_member_state_via_state_endpoint_is_403(hs: TestHomeserver) -> None:
    """#43: status and errcode agree."""
    alice = await hs.login("alice")
    room = await alice.create_room()
    resp = await alice.http.put(
        f"{PREFIX}/_matrix/client/v3/rooms/{room}/state/m.room.member/{alice.user_id}",
        json={"membership": "join"},
        headers={"Authorization": f"Bearer {alice.token}"},
    )
    assert resp.status_code == 403 and resp.json()["errcode"] == "M_FORBIDDEN"


async def test_public_rooms_total_counts_every_room(hs: TestHomeserver) -> None:
    """#45: total_room_count_estimate isn't capped by limit."""
    alice = await hs.login("alice")
    for i in range(3):
        await alice.create_room(name=f"Public {i}", preset="public_chat", visibility="public")
    page = await alice.post("/v3/publicRooms", {"limit": 1})
    assert len(page["chunk"]) == 1
    assert page["total_room_count_estimate"] == 3


async def test_forget(hs: TestHomeserver) -> None:
    """#46: a forgotten room's history is closed and it leaves /sync; rejoining
    brings it back."""
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room = await alice.create_room(preset="public_chat")
    await bob.post(f"/v3/rooms/{room}/join")
    await alice.send(room, "before bob left")
    since = (await bob.sync())["next_batch"]

    assert await status_of(bob.post(f"/v3/rooms/{room}/forget")) == 400  # still joined
    await bob.post(f"/v3/rooms/{room}/leave")
    await bob.get(f"/v3/rooms/{room}/messages", params={"dir": "b"})  # still readable
    await bob.post(f"/v3/rooms/{room}/forget")
    assert await status_of(bob.get(f"/v3/rooms/{room}/messages", params={"dir": "b"})) == 403
    sync = await bob.sync(since=since)
    assert room not in sync["rooms"]["leave"]

    await bob.post(f"/v3/rooms/{room}/join")
    await bob.get(f"/v3/rooms/{room}/messages", params={"dir": "b"})
    assert await status_of(bob.post(f"/v3/rooms/{room}/forget")) == 400


async def test_remote_alias_lists_the_remote_servers(servers: Any) -> None:
    """#47: the servers in a remote alias lookup are the ones its server named."""
    net, eng, sales = servers
    _alice, carol, room = await joined_pair(
        net, eng, sales, preset="public_chat", room_alias_name="deals"
    )
    found = await carol.get(f"/v3/directory/room/%23deals:{ENG}")
    assert found["room_id"] == room
    assert found["servers"][0] == ENG
    assert set(found["servers"]) == {ENG, sales.server_name}
    local = await _alice.get(f"/v3/directory/room/%23deals:{ENG}")
    assert local["servers"] == found["servers"]
