import asyncio
import signal
from typing import Any

import pytest

from fast_chat_server.core.redaction import redact_event
from fast_chat_server.core.room_versions import get_room_version
from fast_chat_server.core.signing import verify_signed_json
from fast_chat_server.testing.harness import MatrixTestError, TestHomeserver


def timeline(sync: dict[str, Any], room_id: str) -> list[dict[str, Any]]:
    return list(sync["rooms"]["join"][room_id]["timeline"]["events"])


def bodies(events: list[dict[str, Any]]) -> list[str]:
    return [e["content"]["body"] for e in events if e["type"] == "m.room.message"]


async def test_create_room_and_initial_sync(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room(name="Platform", topic="infra", room_alias_name="platform")
    sync = await alice.sync()
    room = sync["rooms"]["join"][room_id]
    types = [e["type"] for e in room["state"]["events"] + room["timeline"]["events"]]
    for expected in (
        "m.room.create",
        "m.room.member",
        "m.room.power_levels",
        "m.room.join_rules",
        "m.room.history_visibility",
        "m.room.name",
        "m.room.topic",
        "m.room.canonical_alias",
    ):
        assert expected in types
    assert room["summary"]["m.joined_member_count"] == 1
    assert sync["next_batch"].startswith("s")
    alias = await alice.get("/v3/directory/room/%23platform:eng.corp.example")
    assert alias["room_id"] == room_id
    name = await alice.get(f"/v3/rooms/{room_id}/state/m.room.name")
    assert name == {"name": "Platform"}


async def test_events_are_signed_and_hashed(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    event_id = await alice.send(room_id, "hello")
    async with hs.server.db.read() as session:
        events = await hs.server.events.get_events(session, [event_id])
    import json

    pdu = json.loads(events[event_id].json)
    version = get_room_version("11")
    verify_signed_json(
        redact_event(pdu, version), hs.settings.server_name, hs.server.signing_key.verify_key
    )
    from fast_chat_server.core.hashing import check_content_hash, compute_event_id

    check_content_hash(pdu, version)
    assert compute_event_id(pdu, version) == event_id


async def test_messages_invite_join_and_incremental_sync(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room_id = await alice.create_room(name="chat")
    bob_sync = await bob.sync()
    assert room_id not in bob_sync["rooms"]["join"]

    await alice.post(f"/v3/rooms/{room_id}/invite", {"user_id": bob.user_id})
    bob_sync2 = await bob.sync(since=bob_sync["next_batch"])
    invite = bob_sync2["rooms"]["invite"][room_id]["invite_state"]["events"]
    assert any(e["type"] == "m.room.name" for e in invite)
    assert any(e["type"] == "m.room.member" and e["state_key"] == bob.user_id for e in invite)

    await bob.post(f"/v3/rooms/{room_id}/join")
    await alice.send(room_id, "hi bob")
    bob_sync3 = await bob.sync(since=bob_sync2["next_batch"])
    # Newly joined: full state plus timeline
    assert "hi bob" in bodies(timeline(bob_sync3, room_id))
    joined_room = bob_sync3["rooms"]["join"][room_id]
    seen_types = {e["type"] for e in joined_room["state"]["events"] + timeline(bob_sync3, room_id)}
    assert {"m.room.create", "m.room.power_levels", "m.room.name"} <= seen_types

    alice_sync = await alice.sync()
    await bob.send(room_id, "hi alice")
    incremental = await alice.sync(since=alice_sync["next_batch"])
    assert bodies(timeline(incremental, room_id)) == ["hi alice"]
    assert incremental["rooms"]["join"][room_id]["state"]["events"] == []

    joined = await alice.get(f"/v3/rooms/{room_id}/joined_members")
    assert set(joined["joined"]) == {alice.user_id, bob.user_id}


async def test_txn_id_idempotency_and_transaction_id(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    first = await alice.put(
        f"/v3/rooms/{room_id}/send/m.room.message/abc", {"msgtype": "m.text", "body": "once"}
    )
    second = await alice.put(
        f"/v3/rooms/{room_id}/send/m.room.message/abc", {"msgtype": "m.text", "body": "once"}
    )
    assert first == second
    sync = await alice.sync()
    events = [e for e in timeline(sync, room_id) if e["type"] == "m.room.message"]
    assert len(events) == 1
    assert events[0]["unsigned"]["transaction_id"] == "abc"


async def test_long_poll_wakes_on_new_message(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room_id = await alice.create_room(preset="public_chat")
    await bob.post(f"/v3/join/{room_id}")
    since = (await bob.sync())["next_batch"]

    waiter = asyncio.create_task(bob.sync(since=since, timeout=10_000))
    await asyncio.sleep(0.2)
    assert not waiter.done()
    await alice.send(room_id, "wake up")
    result = await asyncio.wait_for(waiter, 5)
    assert bodies(timeline(result, room_id)) == ["wake up"]


async def test_long_poll_times_out_empty(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    since = (await alice.sync())["next_batch"]
    result = await alice.sync(since=since, timeout=300)
    assert result["rooms"]["join"] == {}
    assert result["next_batch"] == since


async def test_long_poll_returns_when_the_server_begins_shutdown(hs: TestHomeserver) -> None:
    """Long polls end with an empty answer when shutdown begins, so the web server's
    graceful shutdown neither waits for them nor cancels them (a 500 and a traceback)."""
    alice = await hs.login("alice")
    since = (await alice.sync())["next_batch"]
    waiter = asyncio.create_task(alice.sync(since=since, timeout=30_000))
    await asyncio.sleep(0.2)
    assert not waiter.done()

    hs.server.begin_shutdown()
    result = await asyncio.wait_for(waiter, 2)
    assert result["next_batch"] == since
    # Requests that arrive during the shutdown don't wait either.
    again = await asyncio.wait_for(alice.sync(since=since, timeout=30_000), 2)
    assert again["next_batch"] == since


async def test_shutdown_signals_release_long_polls() -> None:
    """The server chains a handler in front of the web server's SIGINT/SIGTERM
    handlers while it runs, and puts theirs back when it stops."""
    calls: list[int] = []

    def web_server_handler(signum: int, frame: object) -> None:
        calls.append(signum)

    original = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, web_server_handler)
    try:
        async with TestHomeserver() as hs:
            ours = signal.getsignal(signal.SIGTERM)
            assert callable(ours) and ours is not web_server_handler
            alice = await hs.login("alice")
            since = (await alice.sync())["next_batch"]
            waiter = asyncio.create_task(alice.sync(since=since, timeout=30_000))
            await asyncio.sleep(0.2)

            ours(signal.SIGTERM, None)  # as the signal would
            assert calls == [signal.SIGTERM]  # the web server still hears of it
            result = await asyncio.wait_for(waiter, 2)
            assert result["next_batch"] == since
        assert signal.getsignal(signal.SIGTERM) is web_server_handler
    finally:
        signal.signal(signal.SIGTERM, original)


async def test_permissions(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room_id = await alice.create_room()
    # Not joined: cannot send or read.
    with pytest.raises(MatrixTestError) as exc:
        await bob.send(room_id, "let me in")
    assert exc.value.status == 403
    with pytest.raises(MatrixTestError):
        await bob.get(f"/v3/rooms/{room_id}/messages")
    # Invite-only: cannot join without invite.
    with pytest.raises(MatrixTestError):
        await bob.post(f"/v3/rooms/{room_id}/join")
    await alice.post(f"/v3/rooms/{room_id}/invite", {"user_id": bob.user_id})
    await bob.post(f"/v3/rooms/{room_id}/join")
    # Bob (power 0) cannot change the name (state_default 50) or kick Alice.
    with pytest.raises(MatrixTestError):
        await bob.put(f"/v3/rooms/{room_id}/state/m.room.name", {"name": "mine"})
    with pytest.raises(MatrixTestError):
        await bob.post(f"/v3/rooms/{room_id}/kick", {"user_id": alice.user_id})
    # Alice can kick and ban Bob.
    await alice.post(f"/v3/rooms/{room_id}/ban", {"user_id": bob.user_id, "reason": "spam"})
    with pytest.raises(MatrixTestError):
        await bob.post(f"/v3/rooms/{room_id}/join")


async def test_encryption_disabled(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    with pytest.raises(MatrixTestError) as exc:
        await alice.put(
            f"/v3/rooms/{room_id}/state/m.room.encryption", {"algorithm": "m.megolm.v1.aes-sha2"}
        )
    assert exc.value.status == 403
    with pytest.raises(MatrixTestError):
        await alice.create_room(
            initial_state=[
                {
                    "type": "m.room.encryption",
                    "state_key": "",
                    "content": {"algorithm": "m.megolm.v1.aes-sha2"},
                }
            ]
        )


async def test_pagination(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    for i in range(25):
        await alice.send(room_id, f"m{i}")
    sync = await alice.sync(filter='{"room":{"timeline":{"limit":5}}}')
    room = sync["rooms"]["join"][room_id]
    assert bodies(room["timeline"]["events"]) == [f"m{i}" for i in range(20, 25)]
    assert room["timeline"]["limited"] is True

    seen: list[str] = []
    token = room["timeline"]["prev_batch"]
    while token:
        page = await alice.get(
            f"/v3/rooms/{room_id}/messages", params={"from": token, "dir": "b", "limit": 7}
        )
        seen.extend(bodies(page["chunk"]))
        token = page.get("end")
    assert seen == [f"m{i}" for i in range(19, -1, -1)]

    forward = await alice.get(f"/v3/rooms/{room_id}/messages", params={"dir": "f", "limit": 100})
    assert bodies(forward["chunk"]) == [f"m{i}" for i in range(25)]
    assert forward["chunk"][0]["type"] == "m.room.create"


async def test_redaction(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    event_id = await alice.send(room_id, "oops secret")
    await alice.put(f"/v3/rooms/{room_id}/redact/{event_id}/r1", {"reason": "typo"})
    event = await alice.get(f"/v3/rooms/{room_id}/event/{event_id}")
    assert event["content"] == {}
    assert event["unsigned"]["redacted_because"]["content"]["reason"] == "typo"
    assert event["unsigned"]["redacted_because"]["redacts"] == event_id


async def test_profile_change_updates_membership(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    await alice.put(f"/v3/profile/{alice.user_id}/displayname", {"displayname": "Ally"})
    member = await alice.get(
        f"/v3/rooms/{room_id}/state/m.room.member/{alice.user_id}", params={"format": "event"}
    )
    assert member["content"]["displayname"] == "Ally"
    assert member["unsigned"]["prev_content"]["displayname"] == "Alice Anders"
    assert (await alice.get(f"/v3/profile/{alice.user_id}/displayname")) == {"displayname": "Ally"}


async def test_typing_and_receipts(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room_id = await alice.create_room(preset="public_chat")
    await bob.post(f"/v3/join/{room_id}")
    since = (await bob.sync())["next_batch"]
    await alice.put(
        f"/v3/rooms/{room_id}/typing/{alice.user_id}", {"typing": True, "timeout": 5000}
    )
    result = await bob.sync(since=since)
    ephemeral = result["rooms"]["join"][room_id]["ephemeral"]["events"]
    assert {"type": "m.typing", "content": {"user_ids": [alice.user_id]}} in ephemeral

    event_id = await alice.send(room_id, "read me")
    since = result["next_batch"]
    await bob.post(f"/v3/rooms/{room_id}/receipt/m.read/{event_id}", {})
    result = await alice.sync(since=since)
    receipts = [
        e
        for e in result["rooms"]["join"][room_id]["ephemeral"]["events"]
        if e["type"] == "m.receipt"
    ]
    assert bob.user_id in receipts[0]["content"][event_id]["m.read"]


async def test_account_data(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    since = (await alice.sync())["next_batch"]
    await alice.put(f"/v3/user/{alice.user_id}/account_data/com.corp.prefs", {"theme": "dark"})
    assert await alice.get(f"/v3/user/{alice.user_id}/account_data/com.corp.prefs") == {
        "theme": "dark"
    }
    result = await alice.sync(since=since)
    assert result["account_data"]["events"] == [
        {"type": "com.corp.prefs", "content": {"theme": "dark"}}
    ]
    bob = await hs.login("bob")
    with pytest.raises(MatrixTestError):
        await bob.get(f"/v3/user/{alice.user_id}/account_data/com.corp.prefs")


async def test_leave_appears_in_sync(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room_id = await alice.create_room(preset="public_chat")
    await bob.post(f"/v3/join/{room_id}")
    since = (await bob.sync())["next_batch"]
    await bob.post(f"/v3/rooms/{room_id}/leave")
    result = await bob.sync(since=since)
    assert room_id in result["rooms"]["leave"]
    assert room_id not in (await bob.get("/v3/joined_rooms"))["joined_rooms"]


async def test_custom_event_types(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    await alice.send(room_id, {"ticket": 42, "status": "open"}, "com.corp.helpdesk.ticket")
    await alice.put(f"/v3/rooms/{room_id}/state/com.corp.board/main", {"columns": ["todo"]})
    sync = await alice.sync()
    room = sync["rooms"]["join"][room_id]
    all_events = room["timeline"]["events"] + room["state"]["events"]
    assert any(e["type"] == "com.corp.helpdesk.ticket" for e in all_events)
    board = await alice.get(f"/v3/rooms/{room_id}/state/com.corp.board/main")
    assert board == {"columns": ["todo"]}


async def test_public_rooms_and_user_directory(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    await hs.login("bob")
    await alice.create_room(name="Announcements", visibility="public")
    await alice.create_room(name="Secret")
    public = await alice.get("/v3/publicRooms")
    assert [r["name"] for r in public["chunk"]] == ["Announcements"]
    found = await alice.post("/v3/user_directory/search", {"search_term": "bob"})
    assert [r["user_id"] for r in found["results"]] == ["@bob:eng.corp.example"]


async def test_context_and_filters(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    room_id = await alice.create_room()
    ids = [await alice.send(room_id, f"c{i}") for i in range(5)]
    ctx = await alice.get(f"/v3/rooms/{room_id}/context/{ids[2]}", params={"limit": 4})
    assert ctx["event"]["content"]["body"] == "c2"
    assert bodies(ctx["events_after"]) == ["c3", "c4"]
    filt = await alice.post(
        f"/v3/user/{alice.user_id}/filter", {"room": {"timeline": {"limit": 2}}}
    )
    sync = await alice.sync(filter=filt["filter_id"])
    assert bodies(timeline(sync, room_id)) == ["c3", "c4"]


async def test_misc_endpoints(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    caps = await alice.get("/v3/capabilities")
    assert caps["capabilities"]["m.room_versions"]["default"] == "11"
    assert "global" in await alice.get("/v3/pushrules/")
    assert (await alice.get(f"/v3/presence/{alice.user_id}/status"))["presence"] == "offline"


async def test_media(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    resp = await alice.http.post(
        "/chat/_matrix/media/v3/upload",
        params={"filename": "a.png"},
        content=b"\x89PNG fake",
        headers={"Authorization": f"Bearer {alice.token}", "Content-Type": "image/png"},
    )
    assert resp.status_code == 200
    mxc = resp.json()["content_uri"]
    server_name, media_id = mxc.removeprefix("mxc://").split("/")
    download = await alice.http.get(
        f"/chat/_matrix/client/v1/media/download/{server_name}/{media_id}",
        headers={"Authorization": f"Bearer {alice.token}"},
    )
    assert download.status_code == 200
    assert download.content == b"\x89PNG fake"
    assert download.headers["content-type"] == "image/png"
    unauth = await alice.http.get(
        f"/chat/_matrix/client/v1/media/download/{server_name}/{media_id}"
    )
    assert unauth.status_code == 401
    legacy = await alice.http.get(f"/chat/_matrix/media/v3/download/{server_name}/{media_id}")
    assert legacy.status_code == 404
    traversal = await alice.http.get(
        f"/chat/_matrix/client/v1/media/download/{server_name}/..%2F..%2Fetc",
        headers={"Authorization": f"Bearer {alice.token}"},
    )
    assert traversal.status_code == 404
