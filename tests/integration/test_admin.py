"""The admin API: access control, users, rooms, media, federation status, audit."""

from __future__ import annotations

from typing import Any

import pytest

from fast_chat_server.media_store import LocalStore
from fast_chat_server.services.media import local_key
from fast_chat_server.testing.harness import MatrixTestClient, MatrixTestError, TestHomeserver
from tests.integration.conftest import SALES

ADMIN = "/chat/_fcs/admin/v1"


async def admin_get(client: MatrixTestClient, path: str, **params: Any) -> Any:
    return await client.get(f"{ADMIN}{path}", params=params or None)


async def admin_post(client: MatrixTestClient, path: str, body: Any = None) -> Any:
    return await client.post(f"{ADMIN}{path}", body or {})


async def upload(client: MatrixTestClient, data: bytes) -> str:
    resp = await client.http.post(
        "/chat/_matrix/media/v3/upload",
        content=data,
        headers={"Authorization": f"Bearer {client.token}", "Content-Type": "text/plain"},
    )
    assert resp.status_code == 200
    return str(resp.json()["content_uri"]).rsplit("/", 1)[1]


async def download_status(client: MatrixTestClient, server_name: str, media_id: str) -> int:
    resp = await client.http.get(
        f"/chat/_matrix/client/v1/media/download/{server_name}/{media_id}",
        headers={"Authorization": f"Bearer {client.token}"},
    )
    return resp.status_code


async def test_only_admins(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    with pytest.raises(MatrixTestError) as err:
        await admin_get(alice, "/server")
    assert err.value.status == 403
    anon = hs.anonymous()
    with pytest.raises(MatrixTestError) as err:
        await anon.get(f"{ADMIN}/server")
    assert err.value.status == 401

    admin = await hs.login("admin")
    info = await admin_get(admin, "/server")
    assert info["server_name"] == hs.server_name
    assert info["users"] == {"total": 2, "active": 2}


async def test_users(hs: TestHomeserver) -> None:
    admin = await hs.login("admin")
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room = await alice.create_room(name="Team", preset="public_chat")
    await bob.post(f"/v3/join/{room}")

    page = await admin_get(admin, "/users", limit=2)
    assert [u["user_id"] for u in page["users"]] == sorted([admin.user_id, alice.user_id])
    rest = await admin_get(admin, "/users", limit=2, **{"from": page["next_from"]})
    assert [u["user_id"] for u in rest["users"]] == [bob.user_id]
    assert "next_from" not in rest
    found = await admin_get(admin, "/users", search="brown")
    assert [u["user_id"] for u in found["users"]] == [bob.user_id]

    details = await admin_get(admin, f"/users/{bob.user_id}")
    assert details["rooms"] == {room: "join"}
    assert len(details["devices"]) == 1
    assert details["external_ids"] == [{"provider": "gitlab", "subject": "1002"}]

    with pytest.raises(MatrixTestError) as err:
        await admin_post(admin, f"/users/{admin.user_id}/deactivate")
    assert err.value.status == 400

    result = await admin_post(admin, f"/users/{bob.user_id}/deactivate")
    assert result["left_rooms"] == [room]
    with pytest.raises(MatrixTestError) as err:
        await bob.get("/v3/account/whoami")
    assert err.value.status == 401
    members = await alice.get(f"/v3/rooms/{room}/joined_members")
    assert set(members["joined"]) == {alice.user_id}
    # GitLab still lets bob in, but the deactivation sticks.
    with pytest.raises(Exception, match="deactivated"):
        await hs.login("bob")
    found = await admin_get(admin, "/users", deactivated="true")
    assert [u["user_id"] for u in found["users"]] == [bob.user_id]

    await admin_post(admin, f"/users/{bob.user_id}/reactivate")
    bob = await hs.login("bob")
    assert (await bob.get("/v3/account/whoami"))["user_id"] == bob.user_id

    # Logging out everywhere revokes every token.
    second = await hs.login("bob")
    result = await admin_post(admin, f"/users/{bob.user_id}/logout")
    assert result["revoked_tokens"] == 2
    for client in (bob, second):
        with pytest.raises(MatrixTestError):
            await client.get("/v3/account/whoami")

    with pytest.raises(MatrixTestError) as err:
        await admin_get(admin, "/users/@nobody:elsewhere.example")
    assert err.value.status == 404


async def test_room_shutdown(hs: TestHomeserver) -> None:
    admin = await hs.login("admin")
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room = await alice.create_room(
        name="Rumours", preset="public_chat", room_alias_name="rumours", visibility="public"
    )
    await bob.post(f"/v3/join/{room}")
    await alice.create_room(name="Planning")

    rooms = await admin_get(admin, "/rooms", search="rumour")
    assert [r["room_id"] for r in rooms["rooms"]] == [room]
    (summary,) = rooms["rooms"]
    assert summary["name"] == "Rumours"
    assert summary["joined_local_members"] == 2
    assert summary["public"] is True
    assert len((await admin_get(admin, "/rooms"))["rooms"]) == 2

    details = await admin_get(admin, f"/rooms/{room}")
    assert details["members"] == {alice.user_id: "join", bob.user_id: "join"}
    assert details["local_aliases"] == [f"#rumours:{hs.server_name}"]

    result = await admin_post(admin, f"/rooms/{room}/shutdown", {"reason": "policy"})
    assert sorted(result["removed_members"]) == sorted([alice.user_id, bob.user_id])
    details = await admin_get(admin, f"/rooms/{room}")
    assert set(details["members"].values()) == {"leave"}
    assert details["blocked"] is True and details["block"]["reason"] == "policy"
    assert details["local_aliases"] == [] and details["public"] is False
    directory = await alice.post("/v3/publicRooms", {})
    assert room not in [r["room_id"] for r in directory["chunk"]]

    with pytest.raises(MatrixTestError) as err:
        await alice.post(f"/v3/join/{room}")
    assert err.value.status == 403

    await admin_post(admin, f"/rooms/{room}/unblock")
    await alice.post(f"/v3/join/{room}")
    assert (await admin_get(admin, f"/rooms/{room}"))["members"][alice.user_id] == "join"


async def test_media_admin(hs: TestHomeserver) -> None:
    admin = await hs.login("admin")
    alice = await hs.login("alice")
    media_id = await upload(alice, b"leaked roadmap")

    listed = await admin_get(admin, "/media", user_id=alice.user_id)
    assert [m["media_id"] for m in listed["media"]] == [media_id]
    assert listed["media"][0]["size"] == len(b"leaked roadmap")

    await admin_post(admin, f"/media/{media_id}/quarantine")
    assert await download_status(alice, hs.server_name, media_id) == 404
    found = await admin_get(admin, "/media", quarantined="true")
    assert [m["media_id"] for m in found["media"]] == [media_id]
    await admin_post(admin, f"/media/{media_id}/unquarantine")
    assert await download_status(alice, hs.server_name, media_id) == 200

    store = hs.server.media.store
    assert isinstance(store, LocalStore)
    path = store.path(local_key(media_id))
    assert path.exists()
    await admin.request("DELETE", f"{ADMIN}/media/{media_id}")
    assert not path.exists()
    assert await download_status(alice, hs.server_name, media_id) == 404
    assert (await admin_get(admin, "/media"))["media"] == []


async def test_audit_log(hs: TestHomeserver) -> None:
    admin = await hs.login("admin")
    bob = await hs.login("bob")
    await admin_post(admin, f"/users/{bob.user_id}/logout")
    await admin_post(admin, f"/users/{bob.user_id}/deactivate", {"leave_rooms": False})

    log = await admin_get(admin, "/audit")
    assert [(e["admin"], e["action"], e["target"]) for e in log["entries"]] == [
        (admin.user_id, "deactivate_user", bob.user_id),
        (admin.user_id, "logout_user", bob.user_id),
    ]
    assert log["entries"][0]["detail"] == {"leave_rooms": False}
    assert (await admin_get(admin, "/audit", target="@other:x"))["entries"] == []


async def test_federation_destinations(servers: Any) -> None:
    net, eng, sales = servers
    admin = await eng.login("admin")
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room = await alice.create_room(name="Shared", invite=[carol.user_id])
    await net.settle()
    await carol.post(f"/v3/join/{room}")
    await net.settle()

    (dest,) = (await admin_get(admin, "/federation/destinations"))["destinations"]
    assert dest["destination"] == SALES
    assert dest["failures"] == 0 and dest["backing_off"] is False

    net.partition(SALES)
    await alice.send(room, "while sales is down")
    await net.settle()
    (dest,) = (await admin_get(admin, "/federation/destinations"))["destinations"]
    assert dest["failures"] >= 1 and dest["backing_off"] is True
    assert (await admin_get(admin, "/server"))["federation"]["failing_destinations"] == 1

    # Sales comes back; an admin doesn't wait for the backoff to expire.
    net.transport.unreachable.discard(SALES)
    await admin_post(admin, f"/federation/destinations/{SALES}/retry")
    await net.settle()
    (dest,) = (await admin_get(admin, "/federation/destinations"))["destinations"]
    assert dest["failures"] == 0 and dest["backing_off"] is False
    events = await carol.messages(room)
    assert events[-1]["content"].get("body") == "while sales is down"


async def test_retry_after_restart(tmp_path: Any) -> None:
    """After a restart the backoff only lives in the database; retry still wakes it."""
    from fast_chat_server.core.signing import SigningKey
    from fast_chat_server.testing.harness import FederationNetwork
    from tests.integration.conftest import ENG
    from tests.integration.test_federation import joined_pair

    key = SigningKey.generate("k1").to_line()
    eng_db = f"sqlite+aiosqlite:///{tmp_path}/eng.db"
    slow = {"retry_initial_seconds": 600, "retry_max_seconds": 600}
    net = FederationNetwork()
    sales = net.homeserver(
        SALES,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s.db",
        auth={"gitlab": {"allowed_groups": ["sales"]}},
    )
    first = net.homeserver(ENG, database_url=eng_db, signing_key=key, federation=slow)
    async with sales:
        async with first:
            alice, carol, room = await joined_pair(net, first, sales, name="Durable")
            net.partition(SALES)
            await alice.send(room, "queued")
            await net.settle()
        net.servers.remove(first)
        second = net.homeserver(ENG, database_url=eng_db, signing_key=key, federation=slow)
        async with second:
            net.transport.unreachable.discard(SALES)
            admin = await second.login("admin")
            await admin_post(admin, f"/federation/destinations/{SALES}/retry")
            await net.settle()
            assert (await carol.messages(room))[-1]["content"].get("body") == "queued"
