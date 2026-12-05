"""Spaces: rooms grouped under a space room, and GET /v1/rooms/{id}/hierarchy."""

from __future__ import annotations

from typing import Any

import pytest

from fast_chat_server.testing.harness import (
    SERVER_NAME as SERVER,
)
from fast_chat_server.testing.harness import (
    MatrixTestClient,
    MatrixTestError,
    TestHomeserver,
)


async def make_space(client: MatrixTestClient, name: str, **body: Any) -> str:
    return await client.create_room(
        name=name, creation_content={"type": "m.space"}, preset="private_chat", **body
    )


async def add_child(client: MatrixTestClient, space: str, child: str, **content: Any) -> None:
    await client.put(f"/v3/rooms/{space}/state/m.space.child/{child}", {"via": [SERVER], **content})


async def restricted_room(client: MatrixTestClient, space: str, name: str) -> str:
    """A room in the space that the space's members may join without an invite."""
    room = await client.create_room(
        name=name,
        preset="private_chat",
        initial_state=[
            {
                "type": "m.room.join_rules",
                "state_key": "",
                "content": {
                    "join_rule": "restricted",
                    "allow": [{"type": "m.room_membership", "room_id": space}],
                },
            },
            {
                "type": "m.space.parent",
                "state_key": space,
                "content": {"via": [SERVER], "canonical": True},
            },
        ],
    )
    await add_child(client, space, room)
    return room


async def hierarchy(client: MatrixTestClient, space: str, **params: Any) -> dict[str, Any]:
    result: dict[str, Any] = await client.get(f"/v1/rooms/{space}/hierarchy", params=params)
    return result


def names(result: dict[str, Any]) -> list[str]:
    return [room.get("name", "") for room in result["rooms"]]


async def test_space_lists_its_rooms_in_order(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    space = await make_space(alice, "Engineering")
    general = await restricted_room(alice, space, "general")
    random = await restricted_room(alice, space, "random")
    await add_child(alice, space, random, order="a")
    await add_child(alice, space, general, order="b")

    result = await hierarchy(alice, space)
    assert names(result) == ["Engineering", "random", "general"]
    root = result["rooms"][0]
    assert root["room_type"] == "m.space"
    assert [c["state_key"] for c in root["children_state"]] == [random, general]
    assert all(c["type"] == "m.space.child" for c in root["children_state"])
    assert "room_type" not in result["rooms"][1]
    assert result["rooms"][1]["join_rule"] == "restricted"
    assert result["rooms"][1]["children_state"] == []
    assert "next_batch" not in result


async def test_members_of_the_space_see_and_join_restricted_rooms(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    bob = await hs.login("bob")
    space = await make_space(alice, "Engineering")
    general = await restricted_room(alice, space, "general")
    secret = await alice.create_room(name="secret", preset="private_chat")
    await add_child(alice, space, secret)

    # Not in the space yet: nothing to see.
    with pytest.raises(MatrixTestError) as err:
        await hierarchy(bob, space)
    assert err.value.status == 403

    await alice.post(f"/v3/rooms/{space}/invite", {"user_id": bob.user_id})
    # Invited: may look at the space, but its restricted rooms need membership.
    assert names(await hierarchy(bob, space)) == ["Engineering"]

    await bob.post(f"/v3/join/{space}")
    # Joined: sees the restricted room, not the invite-only one.
    assert names(await hierarchy(bob, space)) == ["Engineering", "general"]
    await bob.post(f"/v3/join/{general}")
    joined = await bob.get("/v3/joined_rooms")
    assert general in joined["joined_rooms"]


async def test_removed_children_and_suggested_only(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    space = await make_space(alice, "Engineering")
    general = await restricted_room(alice, space, "general")
    random = await restricted_room(alice, space, "random")
    await add_child(alice, space, general, suggested=True)

    assert names(await hierarchy(alice, space, suggested_only="true")) == [
        "Engineering",
        "general",
    ]
    # An m.space.child with no via removes the child.
    await alice.put(f"/v3/rooms/{space}/state/m.space.child/{random}", {})
    assert names(await hierarchy(alice, space)) == ["Engineering", "general"]


async def test_nested_spaces_depth_and_pages(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    top = await make_space(alice, "Company")
    sub = await make_space(alice, "Engineering")
    await add_child(alice, top, sub)
    rooms = [await restricted_room(alice, sub, f"room {i}") for i in range(3)]
    # A loop back to the top doesn't repeat it.
    await add_child(alice, sub, top)

    full = await hierarchy(alice, top)
    assert names(full) == ["Company", "Engineering", "room 0", "room 1", "room 2"]
    assert names(await hierarchy(alice, top, max_depth=1)) == ["Company", "Engineering"]

    first = await hierarchy(alice, top, limit=2)
    assert names(first) == ["Company", "Engineering"]
    second = await hierarchy(alice, top, limit=2, **{"from": first["next_batch"]})
    assert names(second) == ["room 0", "room 1"]
    third = await hierarchy(alice, top, limit=2, **{"from": second["next_batch"]})
    assert [r["room_id"] for r in third["rooms"]] == [rooms[2]]
    assert "next_batch" not in third

    with pytest.raises(MatrixTestError) as err:
        await hierarchy(alice, top, **{"from": "nonsense"})
    assert err.value.status == 400


async def test_unknown_rooms(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    space = await make_space(alice, "Engineering")
    await add_child(alice, space, f"!unknown:{SERVER}")
    assert names(await hierarchy(alice, space)) == ["Engineering"]

    with pytest.raises(MatrixTestError) as err:
        await hierarchy(alice, f"!nope:{SERVER}")
    assert err.value.status == 404
