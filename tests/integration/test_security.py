"""Regression tests for security issues (GitHub issues #5 to #16)."""

from __future__ import annotations

from typing import Any

import pytest

from fast_chat_server.testing.harness import TestHomeserver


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
    assert bob.user_id in receipts_in(await bob.sync(since=bob_since), room)[event_id][
        "m.read.private"
    ]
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
