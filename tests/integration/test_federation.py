"""Two in-process servers federating: invites, joins, messages, state, EDUs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from fast_chat_server.testing.harness import FederationNetwork, MatrixTestClient, TestHomeserver
from tests.conftest import POSTGRES_URL, reset_postgres

ENG = "eng.corp.example"
SALES = "sales.corp.example"


@pytest.fixture
async def servers(tmp_path: Any) -> AsyncIterator[tuple[FederationNetwork, TestHomeserver, TestHomeserver]]:
    """eng on SQLite, sales on Postgres when available (else SQLite)."""
    net = FederationNetwork()
    sales_db = f"sqlite+aiosqlite:///{tmp_path}/sales.db"
    if POSTGRES_URL:
        await reset_postgres(POSTGRES_URL)
        sales_db = POSTGRES_URL
    eng = net.homeserver(ENG, database_url=f"sqlite+aiosqlite:///{tmp_path}/eng.db")
    sales = net.homeserver(
        SALES, database_url=sales_db, auth={"gitlab": {"allowed_groups": ["sales", "eng"]}}
    )
    async with eng, sales:
        yield net, eng, sales


async def texts(client: MatrixTestClient, room_id: str) -> list[tuple[str, str]]:
    events = await client.messages(room_id)
    return [(e["sender"], e["content"]["body"]) for e in events if e["type"] == "m.room.message"]


async def members(client: MatrixTestClient, room_id: str) -> dict[str, str]:
    state = await client.get(f"/v3/rooms/{room_id}/state")
    return {e["state_key"]: e["content"]["membership"] for e in state if e["type"] == "m.room.member"}


async def test_invite_join_and_chat(servers: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    assert carol.user_id == f"@carol:{SALES}"

    room = await alice.create_room(name="Deal desk", invite=[carol.user_id])
    await net.settle()

    sync = await carol.sync()
    invite = sync["rooms"]["invite"][room]["invite_state"]["events"]
    assert any(e["type"] == "m.room.name" and e["content"]["name"] == "Deal desk" for e in invite)

    await carol.post(f"/v3/join/{room}")
    await net.settle()
    expected = {alice.user_id: "join", carol.user_id: "join"}
    assert await members(alice, room) == expected
    assert await members(carol, room) == expected

    await alice.send(room, "hello sales")
    await net.settle()
    await carol.send(room, "hi eng")
    await net.settle()
    want = [(alice.user_id, "hello sales"), (carol.user_id, "hi eng")]
    assert await texts(alice, room) == want
    assert await texts(carol, room) == want

    # State changes travel too.
    await alice.put(f"/v3/rooms/{room}/state/m.room.topic", {"topic": "Q4 deals"})
    await net.settle()
    topic = await carol.get(f"/v3/rooms/{room}/state/m.room.topic")
    assert topic == {"topic": "Q4 deals"}

    # Typing and receipts (EDUs).
    await carol.put(f"/v3/rooms/{room}/typing/{carol.user_id}", {"typing": True, "timeout": 30000})
    await net.settle()
    sync = await alice.sync()
    typing = [e for e in sync["rooms"]["join"][room]["ephemeral"]["events"] if e["type"] == "m.typing"]
    assert typing and carol.user_id in typing[0]["content"]["user_ids"]

    await carol.post(f"/v3/rooms/{room}/leave")
    await net.settle()
    assert (await members(alice, room))[carol.user_id] == "leave"


async def test_join_by_remote_alias_and_reject_invite(servers: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room = await alice.create_room(name="Open", preset="public_chat", room_alias_name="open")
    joined = await carol.post(f"/v3/join/%23open:{ENG}")
    assert joined["room_id"] == room
    await net.settle()
    assert (await members(alice, room))[carol.user_id] == "join"

    private = await alice.create_room(name="Private", invite=[carol.user_id])
    await net.settle()
    await carol.post(f"/v3/rooms/{private}/leave")
    await net.settle()
    assert (await members(alice, private))[carol.user_id] == "leave"
    sync = await carol.sync()
    assert private not in sync["rooms"]["invite"]


async def test_uninvited_join_is_refused(servers: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room = await alice.create_room(name="Closed")
    with pytest.raises(AssertionError) as info:
        await carol.post(f"/v3/join/{room}")
    assert getattr(info.value, "status", None) == 403
