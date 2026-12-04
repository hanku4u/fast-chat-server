"""State resolution v2 against the classic scenarios (the same graphs Synapse and
the spec's examples use): ban vs power levels, join-rule evasion, topic resets,
mainline ordering."""

from __future__ import annotations

from graphlib import TopologicalSorter
from itertools import pairwise
from typing import Any

import pytest

from fast_chat_server.core.auth_rules import auth_types_for_event
from fast_chat_server.core.room_versions import get_room_version
from fast_chat_server.core.state_res import auth_chain, resolve_state

VERSION = get_room_version("10")
ALICE, BOB, CHARLIE, EVELYN, ZARA = (
    f"@{n}:example.com" for n in ("alice", "bob", "charlie", "evelyn", "zara")
)
JOIN = {"membership": "join"}


def ev(node: str, sender: str, type_: str, state_key: str | None, content: Any) -> dict[str, Any]:
    event: dict[str, Any] = {"node": node, "sender": sender, "type": type_, "content": content}
    if state_key is not None:
        event["state_key"] = state_key
    return event


INITIAL = [
    ev("CREATE", ALICE, "m.room.create", "", {"creator": ALICE}),
    ev("IMA", ALICE, "m.room.member", ALICE, JOIN),
    ev("IPOWER", ALICE, "m.room.power_levels", "", {"users": {ALICE: 100}}),
    ev("IJR", ALICE, "m.room.join_rules", "", {"join_rule": "public"}),
    ev("IMB", BOB, "m.room.member", BOB, JOIN),
    ev("IMC", CHARLIE, "m.room.member", CHARLIE, JOIN),
    ev("IMZ", ZARA, "m.room.member", ZARA, JOIN),
    ev("START", ZARA, "m.room.message", None, {}),
    ev("END", ZARA, "m.room.message", None, {}),
]
INITIAL_EDGES = ["START", "IMZ", "IMC", "IMB", "IJR", "IPOWER", "IMA", "CREATE"]


def event_id(node: str) -> str:
    return f"${node}:example.com"


def check(events: list[dict[str, Any]], edges: list[list[str]], expected: list[str]) -> None:
    nodes = {e["node"]: e for e in [*INITIAL, *events]}
    prevs: dict[str, set[str]] = {n: set() for n in nodes}
    for chain in [INITIAL_EDGES, *edges]:
        for child, parent in pairwise(chain):
            prevs[child].add(parent)

    event_map: dict[str, dict[str, Any]] = {}
    state_after: dict[str, dict[tuple[str, str], str]] = {}
    sorter = TopologicalSorter(prevs)
    sorter.prepare()
    ts = 0
    while sorter.is_active():
        for node in sorted(sorter.get_ready()):
            sets = [state_after[p] for p in sorted(prevs[node])]
            before = resolve_state(sets, event_map, VERSION) if sets else {}
            fake = nodes[node]
            event = {
                "room_id": "!room:example.com",
                "sender": fake["sender"],
                "type": fake["type"],
                "content": fake["content"],
                "origin_server_ts": fake.get("ts", ts),
                "prev_events": [event_id(p) for p in prevs[node]],
            }
            ts += 1
            if "state_key" in fake:
                event["state_key"] = fake["state_key"]
            event["auth_events"] = sorted(
                before[k] for k in auth_types_for_event(event, VERSION) if k in before
            )
            event_map[event_id(node)] = event
            after = dict(before)
            if "state_key" in fake:
                after[(fake["type"], fake["state_key"])] = event_id(node)
            state_after[node] = after
            sorter.done(node)

    want = {(nodes[n]["type"], nodes[n]["state_key"]): event_id(n) for n in expected}
    start, end = state_after["START"], state_after["END"]
    got = {k: v for k, v in end.items() if k in want or start.get(k) != v}
    assert got == want


def test_ban_vs_pl() -> None:
    check(
        [
            ev("PA", ALICE, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
            ev("MA", ALICE, "m.room.member", ALICE, JOIN),
            ev("MB", ALICE, "m.room.member", BOB, {"membership": "ban"}),
            ev("PB", BOB, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
        ],
        [["END", "MB", "MA", "PA", "START"], ["END", "PB", "PA"]],
        ["PA", "MA", "MB"],
    )


def test_join_rule_evasion() -> None:
    check(
        [
            ev("JR", ALICE, "m.room.join_rules", "", {"join_rules": "private"}),
            ev("ME", EVELYN, "m.room.member", EVELYN, JOIN),
        ],
        [["END", "JR", "START"], ["END", "ME", "START"]],
        ["JR"],
    )


def test_offtopic_pl() -> None:
    check(
        [
            ev("PA", ALICE, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
            ev("PB", BOB, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50, CHARLIE: 50}}),
            ev(
                "PC",
                CHARLIE,
                "m.room.power_levels",
                "",
                {"users": {ALICE: 100, BOB: 50, CHARLIE: 0}},
            ),
        ],
        [["END", "PC", "PB", "PA", "START"], ["END", "PA"]],
        ["PC"],
    )


TOPIC_EVENTS = [
    ev("T1", ALICE, "m.room.topic", "", {}),
    ev("PA1", ALICE, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
    ev("T2", ALICE, "m.room.topic", "", {}),
    ev("PA2", ALICE, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 0}}),
    ev("PB", BOB, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
    ev("T3", BOB, "m.room.topic", "", {}),
]


def test_topic_basic() -> None:
    check(
        TOPIC_EVENTS,
        [["END", "PA2", "T2", "PA1", "T1", "START"], ["END", "T3", "PB", "PA1"]],
        ["PA2", "T2"],
    )


def test_topic_reset() -> None:
    check(
        [
            ev("T1", ALICE, "m.room.topic", "", {}),
            ev("PA", ALICE, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
            ev("T2", BOB, "m.room.topic", "", {}),
            ev("MB", ALICE, "m.room.member", BOB, {"membership": "ban"}),
        ],
        [["END", "MB", "T2", "PA", "T1", "START"], ["END", "T1"]],
        ["T1", "MB", "PA"],
    )


def test_topic() -> None:
    check(
        [
            *TOPIC_EVENTS,
            ev("MZ1", ZARA, "m.room.message", None, {}),
            ev("T4", ALICE, "m.room.topic", "", {}),
        ],
        [
            ["END", "T4", "MZ1", "PA2", "T2", "PA1", "T1", "START"],
            ["END", "MZ1", "T3", "PB", "PA1"],
        ],
        ["T4", "PA2"],
    )


def test_mainline_sort() -> None:
    check(
        [
            ev("T1", ALICE, "m.room.topic", "", {}),
            ev("PA1", ALICE, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
            ev("T2", ALICE, "m.room.topic", "", {}),
            ev(
                "PA2",
                ALICE,
                "m.room.power_levels",
                "",
                {"users": {ALICE: 100, BOB: 50}, "events": {"m.room.power_levels": 100}},
            ),
            ev("PB", BOB, "m.room.power_levels", "", {"users": {ALICE: 100, BOB: 50}}),
            ev("T3", BOB, "m.room.topic", "", {}),
            {**ev("T4", ALICE, "m.room.topic", "", {}), "ts": 10_000},  # sent after T3
        ],
        [
            ["END", "T3", "PA2", "T2", "PA1", "T1", "START"],
            ["END", "T4", "PB", "PA1"],
        ],
        ["T3", "PA2"],
    )


def test_trivial_cases() -> None:
    assert resolve_state([], {}, VERSION) == {}
    one = {("m.room.create", ""): "$a"}
    assert resolve_state([one, dict(one)], {}, VERSION) == one


def test_auth_chain() -> None:
    events = {
        "$a": {"auth_events": []},
        "$b": {"auth_events": ["$a"]},
        "$c": {"auth_events": ["$b", "$a"]},
    }
    assert auth_chain(["$c"], events) == {"$a", "$b"}
    with pytest.raises(LookupError):
        auth_chain(["$missing"], events)
