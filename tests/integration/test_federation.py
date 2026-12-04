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
async def servers(
    tmp_path: Any,
) -> AsyncIterator[tuple[FederationNetwork, TestHomeserver, TestHomeserver]]:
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
    return {
        e["state_key"]: e["content"]["membership"] for e in state if e["type"] == "m.room.member"
    }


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
    typing = [
        e for e in sync["rooms"]["join"][room]["ephemeral"]["events"] if e["type"] == "m.typing"
    ]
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
    _net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room = await alice.create_room(name="Closed")
    with pytest.raises(AssertionError) as info:
        await carol.post(f"/v3/join/{room}")
    assert getattr(info.value, "status", None) == 403


async def joined_pair(
    net: FederationNetwork, eng: TestHomeserver, sales: TestHomeserver, **room: Any
) -> tuple[MatrixTestClient, MatrixTestClient, str]:
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room_id = await alice.create_room(invite=[carol.user_id], **room)
    await net.settle()
    await carol.post(f"/v3/join/{room_id}")
    await net.settle()
    return alice, carol, room_id


async def test_partition_catch_up(servers: Any) -> None:
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales, name="Partitioned")

    net.partition(ENG)
    await carol.send(room, "sent while eng was unreachable")
    await carol.send(room, "and another")
    await alice.send(room, "eng talking to itself")
    net.heal(ENG)
    await net.settle()
    await alice.send(room, "after the partition")  # references both branches
    await net.settle()

    eng_view = await texts(alice, room)
    sales_view = await texts(carol, room)
    assert sorted(eng_view) == sorted(sales_view)
    assert len(eng_view) == 4
    assert eng_view[-1] == (alice.user_id, "after the partition")


async def test_conflicting_state_is_resolved_the_same_way(servers: Any) -> None:
    """Alice demotes Carol while Carol (still a moderator on her side) changes
    the topic. After the partition heals, both servers must agree: the demotion
    wins and Carol's topic change doesn't count."""
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales, name="Conflict")
    await alice.put(f"/v3/rooms/{room}/state/m.room.topic", {"topic": "original"})
    levels = await alice.get(f"/v3/rooms/{room}/state/m.room.power_levels")
    levels["users"][carol.user_id] = 50
    await alice.put(f"/v3/rooms/{room}/state/m.room.power_levels", levels)
    await net.settle()
    assert (await carol.get(f"/v3/rooms/{room}/state/m.room.power_levels"))["users"][
        carol.user_id
    ] == 50

    net.partition(ENG)
    net.partition(SALES)
    levels["users"][carol.user_id] = 0
    await alice.put(f"/v3/rooms/{room}/state/m.room.power_levels", levels)
    await carol.put(f"/v3/rooms/{room}/state/m.room.topic", {"topic": "carol was here"})
    net.heal(ENG)
    net.heal(SALES)
    await net.settle()

    for client in (alice, carol):
        topic = await client.get(f"/v3/rooms/{room}/state/m.room.topic")
        power = await client.get(f"/v3/rooms/{room}/state/m.room.power_levels")
        assert topic == {"topic": "original"}, client.user_id
        assert power["users"].get(carol.user_id, 0) == 0, client.user_id


async def test_ban_is_enforced_on_both_servers(servers: Any) -> None:
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales, name="Moderated")
    await alice.post(f"/v3/rooms/{room}/ban", {"user_id": carol.user_id, "reason": "spam"})
    await net.settle()
    assert (await members(alice, room))[carol.user_id] == "ban"
    with pytest.raises(AssertionError) as info:
        await carol.send(room, "can I still talk?")
    assert getattr(info.value, "status", None) == 403


@pytest.mark.parametrize("trusted", [False, True])
async def test_agent_and_remote_users(tmp_path: Any, trusted: bool) -> None:
    pytest.importorskip("pydantic_ai")
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel

    from fast_chat_server.agents import MatrixAgent

    bot = MatrixAgent(
        localpart="helper",
        model=FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart("on it")])),
        trust_remote_users=trusted,
    )
    net = FederationNetwork()
    eng = net.homeserver(ENG, database_url=f"sqlite+aiosqlite:///{tmp_path}/e.db", agents=[bot])
    sales = net.homeserver(
        SALES,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s.db",
        auth={"gitlab": {"allowed_groups": ["sales"]}},
    )
    async with eng, sales:
        alice, carol, room = await joined_pair(net, eng, sales, name="Help")
        await alice.post(f"/v3/rooms/{room}/invite", {"user_id": f"@helper:{ENG}"})
        await net.settle()
        await carol.send(room, "helper, can you look at ticket 7?")
        await net.settle()
        replies = [s for s, _ in await texts(carol, room) if s == f"@helper:{ENG}"]
        assert len(replies) == (1 if trusted else 0)


async def test_queued_events_survive_a_restart(tmp_path: Any) -> None:
    from fast_chat_server.core.signing import SigningKey

    key = SigningKey.generate("k1").to_line()
    eng_db = f"sqlite+aiosqlite:///{tmp_path}/eng.db"
    net = FederationNetwork()
    sales = net.homeserver(
        SALES,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s.db",
        auth={"gitlab": {"allowed_groups": ["sales"]}},
    )
    first = net.homeserver(ENG, database_url=eng_db, signing_key=key)
    async with sales:
        async with first:
            alice, carol, room = await joined_pair(net, first, sales, name="Durable")
            net.partition(SALES)
            await alice.send(room, "queued while sales was down")
            await net.settle()
        # eng restarts with the same database; sales comes back afterwards.
        net.servers.remove(first)
        second = net.homeserver(ENG, database_url=eng_db, signing_key=key)
        async with second:
            net.heal(SALES)
            await net.settle()
            assert (alice.user_id, "queued while sales was down") in await texts(carol, room)
