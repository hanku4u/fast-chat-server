"""Redaction algorithm per room version. Cases mirror the spec's rules and match
the behaviour of Synapse's pruning tests, so reference hashes agree across servers."""

from typing import Any

import pytest

from fast_chat_server.core.redaction import redact_event
from fast_chat_server.core.room_versions import get_room_version


def redact(event: dict[str, Any], version: str) -> dict[str, Any]:
    return redact_event(event, get_room_version(version))


BASE = {
    "event_id": "$3:domain",
    "room_id": "!1:domain",
    "sender": "@2:domain",
    "depth": 4,
    "prev_events": [],
    "auth_events": [],
    "origin_server_ts": 1234,
    "hashes": {"sha256": "abc"},
    "signatures": {"domain": {"ed25519:1": "sig"}},
}


def test_top_level_keys_pre_v11() -> None:
    event = {
        **BASE,
        "type": "A",
        "state_key": "B",
        "content": {"other": "x"},
        "origin": "domain",
        "membership": "join",
        "prev_state": [],
        "unsigned": {"age": 5},
        "junk": 1,
    }
    out = redact(event, "10")
    assert out == {
        **BASE,
        "type": "A",
        "state_key": "B",
        "content": {},
        "origin": "domain",
        "membership": "join",
        "prev_state": [],
    }


def test_v11_drops_origin_membership_prev_state() -> None:
    event = {
        **BASE,
        "type": "A",
        "content": {},
        "origin": "d",
        "membership": "join",
        "prev_state": [],
    }
    assert redact(event, "11") == {**BASE, "type": "A", "content": {}}


def test_input_not_mutated() -> None:
    event = {**BASE, "type": "m.room.message", "content": {"body": "hi"}}
    redact(event, "11")
    assert event["content"] == {"body": "hi"}


@pytest.mark.parametrize(
    ("event_type", "content", "version", "expected"),
    [
        ("m.room.member", {"membership": "join", "x": 1}, "1", {"membership": "join"}),
        (
            "m.room.member",
            {"membership": "join", "join_authorised_via_users_server": "@u:d", "x": 1},
            "8",
            {"membership": "join"},
        ),
        (
            "m.room.member",
            {"membership": "join", "join_authorised_via_users_server": "@u:d", "x": 1},
            "9",
            {"membership": "join", "join_authorised_via_users_server": "@u:d"},
        ),
        (
            "m.room.member",
            {
                "membership": "invite",
                "third_party_invite": {"display_name": "a", "signed": {"mxid": "@a:b"}},
            },
            "10",
            {"membership": "invite"},
        ),
        (
            "m.room.member",
            {
                "membership": "invite",
                "third_party_invite": {"display_name": "a", "signed": {"mxid": "@a:b"}},
            },
            "11",
            {"membership": "invite", "third_party_invite": {"signed": {"mxid": "@a:b"}}},
        ),
        (
            "m.room.member",
            {"membership": "invite", "third_party_invite": {}},
            "11",
            {"membership": "invite", "third_party_invite": {}},
        ),
        ("m.room.create", {"creator": "@a:b", "x": 1}, "10", {"creator": "@a:b"}),
        ("m.room.create", {"room_version": "11", "x": 1}, "11", {"room_version": "11", "x": 1}),
        (
            "m.room.join_rules",
            {"join_rule": "invite", "allow": [], "x": 1},
            "7",
            {"join_rule": "invite"},
        ),
        (
            "m.room.join_rules",
            {"join_rule": "invite", "allow": [], "x": 1},
            "8",
            {"join_rule": "invite", "allow": []},
        ),
        (
            "m.room.history_visibility",
            {"history_visibility": "shared", "x": 1},
            "11",
            {"history_visibility": "shared"},
        ),
        ("m.room.aliases", {"aliases": ["#a:b"]}, "5", {"aliases": ["#a:b"]}),
        ("m.room.aliases", {"aliases": ["#a:b"]}, "6", {}),
        ("m.room.redaction", {"redacts": "$x"}, "10", {}),
        ("m.room.redaction", {"redacts": "$x"}, "11", {"redacts": "$x"}),
        ("m.room.message", {"body": "secret"}, "11", {}),
    ],
)
def test_content_rules(
    event_type: str, content: dict[str, Any], version: str, expected: dict[str, Any]
) -> None:
    out = redact({**BASE, "type": event_type, "state_key": "", "content": content}, version)
    assert out["content"] == expected


def test_power_levels_invite_kept_only_in_v11() -> None:
    content = {
        "ban": 1,
        "events": {"m.room.name": 100},
        "events_default": 2,
        "invite": 3,
        "kick": 4,
        "redact": 5,
        "state_default": 6,
        "users": {"@a:d": 100},
        "users_default": 7,
        "notifications": {"room": 50},
    }
    event = {**BASE, "type": "m.room.power_levels", "state_key": "", "content": content}
    v10 = redact(event, "10")["content"]
    v11 = redact(event, "11")["content"]
    assert "invite" not in v10 and "notifications" not in v10
    assert v11["invite"] == 3 and "notifications" not in v11
    assert set(v10) == {
        "ban",
        "events",
        "events_default",
        "kick",
        "redact",
        "state_default",
        "users",
        "users_default",
    }


def test_non_dict_content_becomes_empty() -> None:
    assert redact({**BASE, "type": "A", "content": "nope"}, "11")["content"] == {}
