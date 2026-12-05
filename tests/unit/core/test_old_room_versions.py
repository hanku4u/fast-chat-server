"""Rules that only apply to room versions 1-5 (#18, #19)."""

from __future__ import annotations

from typing import Any

import pytest

from fast_chat_server.core.hashing import check_content_hash, hash_and_sign_event
from fast_chat_server.core.redaction import redact_event
from fast_chat_server.core.room_versions import get_room_version
from fast_chat_server.core.signing import SignatureError, SigningKey, verify_signed_json
from fast_chat_server.federation.inbound import PduError, parse_pdu
from tests.unit.core.test_auth_rules import ALICE, CAROL, allowed, base_state, ev

V5 = get_room_version("5")
V10 = get_room_version("10")
KEY = SigningKey.generate("k")


def message(content: dict[str, Any]) -> dict[str, Any]:
    return {
        "room_id": "!r:a.example",
        "sender": ALICE,
        "type": "m.room.message",
        "content": content,
        "origin_server_ts": 1,
        "depth": 3,
        "prev_events": ["$p"],
        "auth_events": ["$a"],
    }


@pytest.mark.parametrize("value", [1.5, 2**60])
def test_v5_events_may_hold_floats_and_large_integers(value: Any) -> None:
    """#18: such events sign, hash, verify and parse in room versions 1-5."""
    pdu = hash_and_sign_event(message({"body": "x", "n": value}), "a.example", KEY, V5)
    check_content_hash(pdu, V5)
    verify_signed_json(redact_event(pdu, V5), "a.example", KEY.verify_key, strict=False)
    assert parse_pdu(pdu, V5)["event_id"].startswith("$")


@pytest.mark.parametrize("value", [1.5, 2**60])
def test_v6_plus_events_with_floats_are_pdu_errors(value: Any) -> None:
    """#18: in later versions they are a PduError (reported for that PDU), not an
    unexpected exception."""
    pdu = hash_and_sign_event(message({"body": "x"}), "a.example", KEY, V10)
    pdu["content"]["n"] = value
    with pytest.raises(PduError, match="canonical JSON"):
        parse_pdu(pdu, V10)


def test_strict_signature_check_on_floats_is_a_signature_error() -> None:
    pdu = hash_and_sign_event(message({"body": "x", "n": 1.5}), "a.example", KEY, V5)
    with pytest.raises(SignatureError):
        verify_signed_json(pdu, "a.example", KEY.verify_key)


@pytest.mark.parametrize(
    "pdu",
    [
        {**message({}), "sender": "not a user"},
        {**message({}), "depth": "3"},
        {**message({}), "origin_server_ts": True},
        {**message({}), "type": 5},
    ],
)
def test_malformed_pdus(pdu: dict[str, Any]) -> None:
    with pytest.raises(PduError):
        parse_pdu(pdu, V10)


def test_aliases_rule_in_v1_to_v5() -> None:
    """#19: m.room.aliases needs a state key equal to the sender's server, and no
    membership or power level."""
    state = base_state()
    aliases = {"aliases": ["#a:b.example"]}
    # CAROL (b.example) isn't in the room and has no power: still allowed for her server.
    assert allowed(ev("m.room.aliases", CAROL, aliases, "b.example"), state, V5)
    assert not allowed(ev("m.room.aliases", CAROL, aliases, "a.example"), state, V5)
    assert not allowed(ev("m.room.aliases", CAROL, aliases), state, V5)
    # From version 6 it is an ordinary state event.
    assert not allowed(ev("m.room.aliases", CAROL, aliases, "b.example"), state, V10)
    assert allowed(ev("m.room.aliases", ALICE, aliases, "a.example"), state, V10)
