"""Regression tests for security issues (GitHub issues #5 to #16)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from fast_chat_server.federation.client import FederationError
from fast_chat_server.storage.models import Event
from fast_chat_server.testing.harness import MatrixTestError, TestHomeserver
from tests.integration.conftest import ENG
from tests.integration.test_federation import joined_pair


def receipts_in(sync: dict[str, Any], room_id: str) -> dict[str, Any]:
    content: dict[str, Any] = {}
    room = sync.get("rooms", {}).get("join", {}).get(room_id, {})
    for e in room.get("ephemeral", {}).get("events", []):
        if e["type"] == "m.receipt":
            for event_id, by_type in e["content"].items():
                for receipt_type, users in by_type.items():
                    content.setdefault(event_id, {}).setdefault(receipt_type, {}).update(users)
    return content


async def test_private_receipts_are_only_visible_to_their_sender(hs: TestHomeserver) -> None:
    """#5: m.read.private receipts are not sent to other room members."""
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    room = await alice.create_room(preset="public_chat")
    await bob.post(f"/v3/join/{room}")
    event_id = await alice.send(room, "hello")
    alice_since = (await alice.sync())["next_batch"]
    bob_since = (await bob.sync())["next_batch"]

    await bob.post(f"/v3/rooms/{room}/receipt/m.read.private/{event_id}", {})

    # Bob sees his own private receipt, incrementally and in an initial sync.
    assert (
        bob.user_id
        in receipts_in(await bob.sync(since=bob_since), room)[event_id]["m.read.private"]
    )
    assert bob.user_id in receipts_in(await bob.sync(), room)[event_id]["m.read.private"]
    # Alice sees nothing of it.
    for sync in (await alice.sync(since=alice_since), await alice.sync()):
        assert "m.read.private" not in receipts_in(sync, room).get(event_id, {})

    # Public receipts are still shared.
    await bob.post(f"/v3/rooms/{room}/receipt/m.read/{event_id}", {})
    assert bob.user_id in receipts_in(await alice.sync(), room)[event_id]["m.read"]


@pytest.mark.parametrize("header", [b"Bearer s\xe9cret", b"\xff\xfe"])
async def test_metrics_token_with_non_ascii_header(tmp_path: Any, header: bytes) -> None:
    """#16: a non-ASCII Authorization header is a 401, not a 500."""
    pytest.importorskip("prometheus_client")
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/m.db",
        metrics={"enabled": True, "bearer_token": "s3cret"},
    ) as hs:
        resp = await hs.anonymous().http.get("/_fcs/metrics", headers={"Authorization": header})
        assert resp.status_code == 401


async def test_search_wildcards_are_literal(hs: TestHomeserver) -> None:
    """#12: % and _ in admin and user directory searches match only themselves."""
    admin = await hs.login("admin")
    alice = await hs.login("alice")
    await hs.login("bob")
    await alice.create_room(name="Team")

    for term in ("%", "_", "a_ice", "\\"):
        users = await admin.get("/chat/_fcs/admin/v1/users", params={"search": term})
        assert users["users"] == [], term
        rooms = await admin.get("/chat/_fcs/admin/v1/rooms", params={"search": term})
        assert rooms["rooms"] == [], term
        found = await alice.post("/v3/user_directory/search", {"search_term": term})
        assert found["results"] == [], term

    # Plain searches still work.
    users = await admin.get("/chat/_fcs/admin/v1/users", params={"search": "alice"})
    assert [u["user_id"] for u in users["users"]] == [alice.user_id]


async def test_publishing_to_the_directory_needs_power(hs: TestHomeserver) -> None:
    """#13: only members who may set the room's address (or server admins) can
    list a room in the directory or remove it."""
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    admin = await hs.login("admin")
    room = await alice.create_room(preset="public_chat")
    await bob.post(f"/v3/join/{room}")

    async def visibility() -> str:
        return str((await alice.get(f"/v3/directory/list/room/{room}"))["visibility"])

    with pytest.raises(MatrixTestError) as err:
        await bob.put(f"/v3/directory/list/room/{room}", {"visibility": "public"})
    assert err.value.status == 403
    assert await visibility() == "private"

    await alice.put(f"/v3/directory/list/room/{room}", {"visibility": "public"})
    assert await visibility() == "public"
    with pytest.raises(MatrixTestError) as err:
        await bob.put(f"/v3/directory/list/room/{room}", {"visibility": "private"})
    assert err.value.status == 403
    assert await visibility() == "public"

    # A server admin needn't be in the room.
    await admin.put(f"/v3/directory/list/room/{room}", {"visibility": "private"})
    assert await visibility() == "private"


@pytest.mark.parametrize(
    "hidden", [{"rejected_reason": "auth"}, {"soft_failed": True}, {"outlier": True}]
)
async def test_event_and_context_hide_invisible_events(
    hs: TestHomeserver, hidden: dict[str, Any]
) -> None:
    """#14: /event and /context don't return rejected, soft-failed or outlier events."""
    alice = await hs.login("alice")
    room = await alice.create_room()
    event_id = await alice.send(room, "hidden")
    await alice.send(room, "after")
    async with hs.server.transaction() as session:
        row = await session.get(Event, event_id)
        assert row is not None
        for key, value in hidden.items():
            setattr(row, key, value)

    for path in (f"/v3/rooms/{room}/event/{event_id}", f"/v3/rooms/{room}/context/{event_id}"):
        with pytest.raises(MatrixTestError) as err:
            await alice.get(path)
        assert err.value.status == 404


async def test_context_returns_state_at_the_event(hs: TestHomeserver) -> None:
    """#14: /context's state is the state at the returned events, not current state."""
    alice = await hs.login("alice")
    room = await alice.create_room()
    await alice.put(f"/v3/rooms/{room}/state/m.room.topic", {"topic": "before"})
    event_id = await alice.send(room, "in the middle")
    await alice.put(f"/v3/rooms/{room}/state/m.room.topic", {"topic": "later"})

    result = await alice.get(f"/v3/rooms/{room}/context/{event_id}", params={"limit": 0})
    assert result["event"]["event_id"] == event_id
    topics = [e["content"]["topic"] for e in result["state"] if e["type"] == "m.room.topic"]
    assert topics == ["before"]


async def test_federation_reads_need_a_joined_member(servers: Any) -> None:
    """#15: a server whose users left can't read what happened after they left."""
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales, name="Leaving")
    as_sales = sales.server.federation.client

    async def readable(event_id: str) -> bool:
        try:
            await as_sales.get_json(ENG, f"/_matrix/federation/v1/event/{event_id}")
            await as_sales.get_json(
                ENG, f"/_matrix/federation/v1/state_ids/{room}", query={"event_id": event_id}
            )
        except FederationError as exc:
            assert exc.status == 403, exc
            return False
        return True

    while_joined = await alice.send(room, "while carol is here")
    await net.settle()
    assert await readable(while_joined)

    await carol.post(f"/v3/rooms/{room}/leave")
    await net.settle()
    after_leaving = await alice.send(room, "after carol left")
    await alice.put(f"/v3/rooms/{room}/state/m.room.topic", {"topic": "secret plans"})

    assert not await readable(after_leaving)
    # History from while sales was in the room stays readable.
    assert await readable(while_joined)
    with pytest.raises(FederationError) as err:
        await as_sales.get_json(
            ENG,
            f"/_matrix/federation/v1/backfill/{room}",
            query={"v": [after_leaving], "limit": 10},
        )
    assert err.value.status == 403


async def test_login_token_can_be_redeemed_once_concurrently(hs: TestHomeserver) -> None:
    """#8: two concurrent logins with one login token: only one succeeds."""
    token = await hs.sso_login_token("bob")
    anon = hs.anonymous()

    async def login() -> int:
        resp = await anon.http.post(
            "/chat/_matrix/client/v3/login", json={"type": "m.login.token", "token": token}
        )
        return resp.status_code

    statuses = await asyncio.gather(*(login() for _ in range(5)))
    assert sorted(statuses) == [200, 403, 403, 403, 403]


async def test_tokens_without_refresh_expire(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7: an access token issued without a refresh token has a maximum lifetime."""
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/t.db",
        auth={"non_refreshable_token_lifetime_seconds": 3600},
    ) as hs:
        bob = await hs.login("bob")
        assert bob.login_response["expires_in_ms"] == 3_600_000  # type: ignore[attr-defined]
        assert "refresh_token" not in bob.login_response  # type: ignore[attr-defined]
        await bob.get("/v3/account/whoami")

        import fast_chat_server.services.auth as auth_module

        real_now = auth_module.now_ms
        monkeypatch.setattr(auth_module, "now_ms", lambda: real_now() + 3_601_000)
        with pytest.raises(MatrixTestError) as err:
            await bob.get("/v3/account/whoami")
        assert err.value.status == 401
        assert err.value.errcode == "M_UNKNOWN_TOKEN"
        # It can't be refreshed, so this is not a soft logout.
        assert err.value.body.get("soft_logout") is False


async def test_tokens_without_refresh_can_live_forever_if_configured(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/t.db",
        auth={"non_refreshable_token_lifetime_seconds": None},
    ) as hs:
        bob = await hs.login("bob")
        assert "expires_in_ms" not in bob.login_response  # type: ignore[attr-defined]
        import fast_chat_server.services.auth as auth_module

        real_now = auth_module.now_ms
        monkeypatch.setattr(auth_module, "now_ms", lambda: real_now() + 10**12)
        await bob.get("/v3/account/whoami")


async def test_concurrent_refreshes_count_as_reuse(hs: TestHomeserver) -> None:
    """#9: two concurrent refreshes of one refresh token can't both succeed."""
    bob = await hs.login("bob", refresh=True)
    refresh_token = bob.login_response["refresh_token"]  # type: ignore[attr-defined]
    anon = hs.anonymous()

    async def refresh() -> tuple[int, dict[str, Any]]:
        resp = await anon.http.post(
            "/chat/_matrix/client/v3/refresh", json={"refresh_token": refresh_token}
        )
        return resp.status_code, resp.json()

    results = await asyncio.gather(*(refresh() for _ in range(3)))
    assert sorted(status for status, _ in results) == [200, 401, 401]
    # Reuse ends the device's session, including the tokens the winner got.
    (winner,) = [body for status, body in results if status == 200]
    resp = await anon.http.get(
        "/chat/_matrix/client/v3/account/whoami",
        headers={"Authorization": f"Bearer {winner['access_token']}"},
    )
    assert resp.status_code == 401


async def test_login_to_an_existing_device_revokes_its_old_tokens(hs: TestHomeserver) -> None:
    """#10: logging in again with a device_id replaces that device's tokens."""
    anon = hs.anonymous()

    async def login(device_id: Any) -> Any:
        token = await hs.sso_login_token("bob")
        return await anon.post(
            "/v3/login",
            {
                "type": "m.login.token",
                "token": token,
                "device_id": device_id,
                "refresh_token": True,
            },
        )

    first = await login("PHONE")
    second = await login("PHONE")
    assert second["device_id"] == "PHONE"
    for token, ok in ((first["access_token"], False), (second["access_token"], True)):
        resp = await anon.http.get(
            "/chat/_matrix/client/v3/account/whoami",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert (resp.status_code == 200) is ok
    resp = await anon.http.post(
        "/chat/_matrix/client/v3/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert resp.status_code == 401

    # A device_id that isn't a string is refused (and doesn't use up the login token).
    token = await hs.sso_login_token("bob")
    for bad in (123, "", "x" * 300, ["A"]):
        with pytest.raises(MatrixTestError) as err:
            await anon.post(
                "/v3/login", {"type": "m.login.token", "token": token, "device_id": bad}
            )
        assert err.value.status == 400
    await anon.post("/v3/login", {"type": "m.login.token", "token": token})


async def test_shut_down_rooms_stay_closed_to_federation(servers: Any) -> None:
    """#6: send_join and inbound /send are refused for a room an admin shut down."""
    net, eng, sales = servers
    _alice, carol, room = await joined_pair(net, eng, sales, name="Doomed", preset="public_chat")
    admin = await eng.login("admin")
    membership = sales.server.federation.membership

    # A join template fetched while the room was open, used after the shutdown.
    await carol.post(f"/v3/rooms/{room}/leave")
    await net.settle()
    template, version = await membership._membership_template(ENG, "join", room, carol.user_id)
    await admin.post(f"/chat/_fcs/admin/v1/rooms/{room}/shutdown", {"reason": "policy"})
    await net.settle()

    event = await membership._sign_template(template, version, {})
    with pytest.raises(FederationError) as err:
        await sales.server.federation.client.put_json(
            ENG,
            f"/_matrix/federation/v2/send_join/{room}/{event['event_id']}",
            {k: v for k, v in event.items() if k != "event_id"},
        )
    assert err.value.status in (403, 404)
    async with eng.server.db.read() as session:
        assert await session.get(Event, event["event_id"]) is None


async def test_inbound_pdus_for_shut_down_rooms_are_dropped(servers: Any) -> None:
    """#6: events from other servers in a room an admin shut down aren't stored."""
    net, eng, sales = servers
    _alice, carol, room = await joined_pair(net, eng, sales, name="Doomed")
    admin = await eng.login("admin")
    await admin.post(f"/chat/_fcs/admin/v1/rooms/{room}/shutdown", {"reason": "policy"})
    await net.settle()

    # Carol (still in sales' copy of the room) talks; replay her event to eng.
    event_id = await carol.send(room, "anyone there?")
    async with sales.server.db.read() as session:
        row = await session.get(Event, event_id)
        assert row is not None
        pdu = {k: v for k, v in json.loads(row.json).items() if k != "event_id"}
    await sales.server.federation.client.put_json(
        ENG, "/_matrix/federation/v1/send/replay1", {"pdus": [pdu], "edus": []}
    )
    async with eng.server.db.read() as session:
        assert await session.get(Event, event_id) is None
