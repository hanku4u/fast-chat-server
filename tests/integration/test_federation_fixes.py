"""Regression tests for federation bugs #17-#28."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import delete, select

from fast_chat_server.core.hashing import compute_event_id, hash_and_sign_event
from fast_chat_server.core.room_versions import RoomVersion
from fast_chat_server.core.signing import SigningKey
from fast_chat_server.services.events import load_event_json, pdu_without_id
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import (
    Event,
    FederationDestination,
    FederationInboundTxn,
    RemoteServerKey,
    RoomForwardExtremity,
)
from fast_chat_server.testing.harness import TestHomeserver
from tests.integration.conftest import ENG, SALES
from tests.integration.test_federation import joined_pair
from tests.integration.test_security import receipts_in


async def forge(
    hs: TestHomeserver, room_id: str, sender: str, content: dict[str, Any], **changes: Any
) -> tuple[dict[str, Any], RoomVersion]:
    """A signed m.room.message PDU from ``hs``, not stored or sent, with ``changes``."""
    async with hs.server.transaction() as session:
        event, _room, version, _state = await hs.server.events.prepare_event(
            session, room_id=room_id, sender=sender, event_type="m.room.message", content=content
        )
    event.update(changes)
    return hash_and_sign_event(event, hs.server_name, hs.server.signing_key, version), version


async def send_txn(
    sender: TestHomeserver, destination: str, txn_id: str, pdus: list[Any], edus: list[Any]
) -> Any:
    return await sender.server.federation.client.put_json(
        destination,
        f"/_matrix/federation/v1/send/{txn_id}",
        {"origin": sender.server_name, "origin_server_ts": now_ms(), "pdus": pdus, "edus": edus},
    )


async def extremities(hs: TestHomeserver, room_id: str) -> set[str]:
    async with hs.server.db.read() as session:
        rows = await session.execute(
            select(RoomForwardExtremity.event_id).where(RoomForwardExtremity.room_id == room_id)
        )
        return set(rows.scalars())


async def test_local_event_keeps_unreferenced_extremities(hs: TestHomeserver) -> None:
    """#17: with more than 10 forward extremities, the ones a new event doesn't
    reference stay, and the next event merges them."""
    alice = await hs.login("alice")
    room = await alice.create_room(name="Many tips")
    tips = [await alice.send(room, f"m{i}") for i in range(12)]
    # Pretend the room's DAG has 12 tips (as after a federation partition).
    async with hs.server.transaction() as session:
        await session.execute(
            delete(RoomForwardExtremity).where(RoomForwardExtremity.room_id == room)
        )
        session.add_all(RoomForwardExtremity(room_id=room, event_id=t) for t in tips)

    first = await alice.send(room, "merge some")
    assert await extremities(hs, room) == {first, *sorted(tips)[10:]}
    second = await alice.send(room, "merge the rest")
    assert await extremities(hs, room) == {second}


async def test_redaction_from_the_senders_server_is_applied(servers: Any) -> None:
    """#20: a redaction by a user on the original sender's server applies, without
    the redact power level. Clients still may only redact their own events."""
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales, preset="public_chat")
    bob = await sales.login("bob")
    await bob.post(f"/v3/join/{room}")
    target = await carol.send(room, "oops")
    await net.settle()

    with pytest.raises(AssertionError) as info:
        await bob.put(f"/v3/rooms/{room}/redact/{target}/r1", {})
    assert getattr(info.value, "status", None) == 403

    # A redaction sales sends on bob's behalf (e.g. a moderation bot on that server).
    async with sales.server.transaction() as session:
        await sales.server.events.create_event(
            session,
            room_id=room,
            sender=bob.user_id,
            event_type="m.room.redaction",
            content={"redacts": target},
        )
    await net.settle()
    seen = await alice.get(f"/v3/rooms/{room}/event/{target}")
    assert seen["content"] == {}


async def test_failed_state_fetch_rejects_only_that_pdu(servers: Any) -> None:
    """#21: a PDU whose prev event's state can't be fetched is reported as an error
    in the /send response; the transaction doesn't fail with a 500."""
    net, eng, sales = servers
    _alice, carol, room = await joined_pair(net, eng, sales)
    pdu, version = await forge(
        sales, room, carol.user_id, {"msgtype": "m.text", "body": "x"}, prev_events=["$unknown"]
    )
    good, _ = await forge(sales, room, carol.user_id, {"msgtype": "m.text", "body": "fine"})
    bad_id = compute_event_id(pdu, version)
    good_id = compute_event_id(good, version)
    response = await send_txn(sales, ENG, "t21", [pdu, good], [])
    assert "error" in response["pdus"][bad_id]
    assert response["pdus"][good_id] == {}


async def test_malformed_edus_are_ignored(servers: Any) -> None:
    """#22: an EDU with an invalid user ID doesn't fail the transaction."""
    net, eng, sales = servers
    _alice, carol, room = await joined_pair(net, eng, sales)
    edus = [
        {"edu_type": "m.typing", "content": {"room_id": room, "user_id": "not a user"}},
        {"edu_type": "m.receipt", "content": {room: {"m.read": {"bad id": {"event_ids": []}}}}},
        {"edu_type": "m.receipt", "content": {room: {"m.read": {carol.user_id: {"data": 1}}}}},
    ]
    assert await send_txn(sales, ENG, "t22", [], edus) == {"pdus": {}}


async def test_concurrent_duplicate_transactions(servers: Any) -> None:
    """#23: the same transaction delivered twice at once is processed once, and
    both deliveries get the same answer."""
    net, eng, sales = servers
    _alice, carol, room = await joined_pair(net, eng, sales)
    pdu, _ = await forge(sales, room, carol.user_id, {"msgtype": "m.text", "body": "once"})
    first, second = await asyncio.gather(
        send_txn(sales, ENG, "t23", [pdu], []), send_txn(sales, ENG, "t23", [pdu], [])
    )
    assert first == second
    assert list(first["pdus"].values()) == [{}]


async def test_old_inbound_transactions_are_pruned(servers: Any) -> None:
    """#23: rows in federation_inbound_txns don't stay forever."""
    _net, eng, sales = servers
    async with eng.server.transaction() as session:
        session.add(FederationInboundTxn(origin=SALES, txn_id="old", response="{}", received_ts=1))
    eng.server.federation.inbound.last_txn_prune_ms = 0
    await send_txn(sales, ENG, "new", [], [])
    async with eng.server.db.read() as session:
        rows = await session.execute(select(FederationInboundTxn.txn_id))
        assert set(rows.scalars()) == {"new"}


async def test_receipts_survive_a_failed_transaction(servers: Any) -> None:
    """#24: EDUs taken for a transaction that fails are sent with the next one."""
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales)
    event_id = await carol.send(room, "read me")
    await net.settle()

    net.partition(SALES)
    await alice.post(f"/v3/rooms/{room}/receipt/m.read/{event_id}", {})
    await net.settle()  # the send fails; eng backs off
    assert eng.server.federation.outbound.is_backing_off(SALES)
    net.heal(SALES)
    await net.settle()
    receipts = receipts_in(await carol.sync(), room)
    assert alice.user_id in receipts.get(event_id, {}).get("m.read", {})


async def test_new_destination_starts_at_the_current_position(servers: Any) -> None:
    """#25: a destination first reached through an EDU isn't sent the room's history."""
    net, eng, sales = servers
    alice = await eng.login("alice")
    carol = await sales.login("carol")
    room = await alice.create_room(name="Open", preset="public_chat", room_alias_name="open")
    for body in ("old 1", "old 2"):
        await alice.send(room, body)
    await carol.post(f"/v3/join/%23open:{ENG}")
    await net.settle()
    async with eng.server.db.read() as session:
        assert await session.get(FederationDestination, SALES) is None

    sent: list[dict[str, Any]] = []
    client = eng.server.federation.client
    real_put = client.put_json

    async def recording_put(destination: str, path: str, body: Any, **kw: Any) -> Any:
        if "/send/" in path:
            sent.extend(body["pdus"])
        return await real_put(destination, path, body, **kw)

    client.put_json = recording_put
    await alice.put(f"/v3/rooms/{room}/typing/{alice.user_id}", {"typing": True, "timeout": 5000})
    await net.settle()
    assert [p["content"].get("body") for p in sent if p["type"] == "m.room.message"] == []


async def test_events_committed_while_reading_are_not_skipped(servers: Any) -> None:
    """#26: an event committed between the sender's reads is still sent."""
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales)
    await net.settle()

    import fast_chat_server.federation.outbound as outbound

    real_position = outbound.current_stream_position
    raced: list[str] = []

    async def racing_position(session: Any, stream: str) -> int:
        if not raced:
            # Another request commits an event while the sender is mid-read, just
            # before it reads the stream position.
            raced.append(await carol.send(room, "raced"))
        return await real_position(session, stream)

    outbound.current_stream_position = racing_position  # type: ignore[assignment]
    try:
        await carol.send(room, "first")
        await net.settle()
    finally:
        outbound.current_stream_position = real_position  # type: ignore[assignment]
    await net.settle()
    bodies = [
        e["content"].get("body")
        for e in (await alice.get(f"/v3/rooms/{room}/messages", params={"dir": "b"}))["chunk"]
        if e["type"] == "m.room.message"
    ]
    assert "raced" in bodies and "first" in bodies


async def test_rotated_key_still_verifies_old_events(servers: Any) -> None:
    """#27: after a key rotation, events signed with the old key still verify."""
    from fast_chat_server.settings import OldVerifyKey

    net, eng, sales = servers
    _alice, carol, room = await joined_pair(net, eng, sales)
    old_pdu, version = await forge(sales, room, carol.user_id, {"msgtype": "m.text", "body": "a"})
    old_key = sales.server.signing_key

    # Rotate sales' key, keeping the old one in old_verify_keys.
    sales.server.signing_key = SigningKey.generate("rotated")
    retired = OldVerifyKey(key=old_key.verify_key.public_base64, expired_ts=now_ms())
    sales.server.settings = sales.server.settings.model_copy(
        update={"old_verify_keys": {old_key.key_id: retired}}
    )
    keys = await eng.server.federation.client.get_json(
        SALES, "/_matrix/key/v2/server", signed=False
    )
    assert list(keys["verify_keys"]) == ["ed25519:rotated"]
    assert keys["old_verify_keys"][old_key.key_id]["key"] == old_key.verify_key.public_base64

    # eng has forgotten sales' keys and fetches them again.
    keyring = eng.server.federation.keyring
    keyring._memory.clear()
    keyring._last_fetch.clear()
    async with eng.server.transaction() as session:
        await session.execute(delete(RemoteServerKey).where(RemoteServerKey.server_name == SALES))
    verified = await keyring.verify_event(old_pdu, version)
    assert verified["content"]["body"] == "a"


async def test_prev_event_known_only_as_outlier(servers: Any) -> None:
    """#28: a PDU whose prev event we hold only as an outlier (fetched as an auth
    event) gets the state at that event from the origin, instead of failing."""
    net, eng, sales = servers
    alice, carol, room = await joined_pair(net, eng, sales)
    sender = sales.server.federation.outbound
    real_ensure = sender._ensure_worker
    sender._ensure_worker = lambda destination: None  # hold sales' outbound traffic
    try:
        # A new member event (an auth event of carol's later events), then a message.
        await carol.put(f"/v3/profile/{carol.user_id}/displayname", {"displayname": "C"})
        message = await carol.send(room, "after the rename")
    finally:
        sender._ensure_worker = real_ensure
    async with sales.server.db.read() as session:
        row = await session.get(Event, message)
        assert row is not None
    pdu = pdu_without_id(load_event_json(row.json, message))
    # Only the message reaches eng: it fetches the member event as an auth event.
    response = await send_txn(sales, ENG, "t28", [pdu], [])
    assert response["pdus"][message] == {}
    seen = await alice.get(f"/v3/rooms/{room}/event/{message}")
    assert seen["content"]["body"] == "after the rename"


async def test_send_reports_bad_pdus_without_failing(servers: Any) -> None:
    """#18: a PDU that isn't valid canonical JSON for the room's version is reported
    as an error for that PDU."""
    net, eng, sales = servers
    _alice, carol, room = await joined_pair(net, eng, sales)
    pdu, _ = await forge(sales, room, carol.user_id, {"msgtype": "m.text", "body": "x"})
    pdu["content"]["amount"] = 1.5  # floats are not allowed from room version 6
    response = await send_txn(sales, ENG, "t18", [pdu], [])
    assert [v.get("error", "") for v in response["pdus"].values()] != [""]
    assert any("canonical JSON" in v.get("error", "") for v in response["pdus"].values())
