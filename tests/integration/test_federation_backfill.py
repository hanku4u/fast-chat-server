"""History from before a server joined a room arrives through /backfill."""

from __future__ import annotations

from typing import Any

from fast_chat_server.testing.harness import MatrixTestClient


async def paginate(client: MatrixTestClient, room_id: str, limit: int) -> list[dict[str, Any]]:
    """Every event the client can page back to, oldest first."""
    events: list[dict[str, Any]] = []
    token = None
    for _ in range(100):
        params: dict[str, Any] = {"dir": "b", "limit": limit}
        if token:
            params["from"] = token
        page = await client.get(f"/v3/rooms/{room_id}/messages", params=params)
        events.extend(page["chunk"])
        token = page.get("end")
        if not token:
            break
    return list(reversed(events))


def bodies(events: list[dict[str, Any]]) -> list[str]:
    return [e["content"].get("body", "<redacted>") for e in events if e["type"] == "m.room.message"]


async def test_joining_server_backfills_history(servers: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")

    room = await alice.create_room(name="Archive")
    for i in range(25):
        await alice.send(room, f"old {i}")
    secret = await alice.put(
        f"/v3/rooms/{room}/send/m.room.message/secret", {"msgtype": "m.text", "body": "oops"}
    )
    await alice.put(f"/v3/rooms/{room}/redact/{secret['event_id']}/r1", {"reason": "typo"})
    await alice.post(f"/v3/rooms/{room}/invite", {"user_id": carol.user_id})
    await net.settle()
    await carol.post(f"/v3/join/{room}")
    await net.settle()
    since = (await carol.sync())["next_batch"]

    # Before paginating, sales only has the join (plus state as outliers).
    alice_view = await paginate(alice, room, limit=50)
    carol_view = await paginate(carol, room, limit=7)

    # Same events in the same order, from the create event to the join.
    assert [e["event_id"] for e in carol_view] == [e["event_id"] for e in alice_view]
    assert carol_view[0]["type"] == "m.room.create"
    want = [f"old {i}" for i in range(25)] + ["<redacted>"]
    assert bodies(carol_view) == want
    # The redaction arrived after its target in the batch, and still applied.
    redacted = next(e for e in carol_view if e["event_id"] == secret["event_id"])
    assert redacted["content"] == {}

    # Backfilled history doesn't show up as new events in /sync.
    sync = await carol.sync(since=since)
    timeline = sync.get("rooms", {}).get("join", {}).get(room, {}).get("timeline", {})
    assert bodies(timeline.get("events", [])) == []

    # New messages still come after the history.
    await alice.send(room, "new")
    await net.settle()
    assert bodies(await paginate(carol, room, limit=50))[-2:] == ["<redacted>", "new"]


async def test_backfill_when_origin_is_down(servers: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room = await alice.create_room(name="Flaky", invite=[carol.user_id])
    for i in range(5):
        await alice.send(room, f"m{i}")
    await net.settle()
    await carol.post(f"/v3/join/{room}")
    await net.settle()

    net.partition(eng.server_name)
    view = await paginate(carol, room, limit=10)
    assert bodies(view) == []
    assert [e["type"] for e in view] == ["m.room.member"]

    # Once eng is back (and the retry delay has passed), history arrives.
    net.heal(eng.server_name)
    sales.server.federation.backfill._empty_until.clear()
    assert bodies(await paginate(carol, room, limit=10)) == [f"m{i}" for i in range(5)]


async def test_tampered_history_is_not_shown(servers: Any, monkeypatch: Any) -> None:
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room = await alice.create_room(name="Audit", invite=[carol.user_id])
    for body in ("a", "b", "c"):
        await alice.send(room, body)
    await net.settle()
    await carol.post(f"/v3/join/{room}")
    await net.settle()

    client = sales.server.federation.client
    real_get = client.get_json

    async def tampering_get(destination: str, path: str, **kw: Any) -> Any:
        body = await real_get(destination, path, **kw)
        if "/backfill/" in path:
            for pdu in body["pdus"]:
                if pdu["content"].get("body") == "b":
                    pdu["content"]["body"] = "forged"
        return body

    monkeypatch.setattr(client, "get_json", tampering_get)
    view = await paginate(carol, room, limit=10)
    # The content hash no longer matches: the event is kept, but redacted.
    assert bodies(view) == ["a", "<redacted>", "c"]


async def test_sync_marks_the_gap_after_a_federated_join(servers: Any) -> None:
    """Clients learn there is older history to page back to (and keep prev_batch)."""
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")

    room = await alice.create_room(name="Deal desk")
    await alice.send(room, "before carol")
    await alice.post(f"/v3/rooms/{room}/invite", {"user_id": carol.user_id})
    await net.settle()
    since = (await carol.sync())["next_batch"]  # carol knows the room as an invite
    await carol.post(f"/v3/join/{room}")
    await net.settle()

    joined = (await carol.sync(since=since))["rooms"]["join"][room]["timeline"]
    assert joined["limited"] is True
    assert joined["prev_batch"]
    assert "before carol" in bodies(await paginate(carol, room, limit=10))

    # A room whose whole history fits in the timeline has no gap.
    local = (await alice.sync())["rooms"]["join"][room]["timeline"]
    assert local["events"][0]["type"] == "m.room.create"
    assert local["limited"] is False
