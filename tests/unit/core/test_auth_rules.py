"""Authorization rules for room versions 10 and 11 (no I/O, hand-built state)."""

from typing import Any

import pytest

from fast_chat_server.core.auth_rules import (
    AuthError,
    auth_types_for_event,
    check_auth_rules,
    get_user_power_level,
)
from fast_chat_server.core.room_versions import get_room_version

V11 = get_room_version("11")
V10 = get_room_version("10")
ROOM = "!r:a.example"
ALICE, BOB, CAROL = "@alice:a.example", "@bob:a.example", "@carol:b.example"


def ev(
    type_: str, sender: str, content: dict[str, Any], state_key: str | None = None, **extra: Any
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": type_,
        "sender": sender,
        "room_id": ROOM,
        "content": content,
        "event_id": f"${type_}-{sender}-{state_key}",
        **extra,
    }
    if state_key is not None:
        event["state_key"] = state_key
    return event


def member(user: str, membership: str, sender: str | None = None, **content: Any) -> dict[str, Any]:
    return ev("m.room.member", sender or user, {"membership": membership, **content}, user)


def base_state(join_rule: str = "invite", **pl: Any) -> dict[tuple[str, str], dict[str, Any]]:
    create = ev("m.room.create", ALICE, {"room_version": "11"}, "")
    power = ev("m.room.power_levels", ALICE, {"users": {ALICE: 100}, **pl}, "")
    rules = ev("m.room.join_rules", ALICE, {"join_rule": join_rule}, "")
    return {
        ("m.room.create", ""): create,
        ("m.room.power_levels", ""): power,
        ("m.room.join_rules", ""): rules,
        ("m.room.member", ALICE): member(ALICE, "join"),
    }


def allowed(
    event: dict[str, Any], state: dict[tuple[str, str], dict[str, Any]], version: Any = V11
) -> bool:
    try:
        check_auth_rules(event, state, version)
    except AuthError:
        return False
    return True


def test_create_rules() -> None:
    assert allowed(ev("m.room.create", ALICE, {"room_version": "11"}, ""), {})
    assert not allowed(ev("m.room.create", ALICE, {}, "", prev_events=["$x"]), {})
    bad_domain = ev("m.room.create", CAROL, {}, "")
    assert not allowed(bad_domain, {})
    assert not allowed(ev("m.room.create", ALICE, {"room_version": "999"}, ""), {})
    # v10 still requires content.creator
    assert not allowed(ev("m.room.create", ALICE, {}, ""), {}, V10)
    assert allowed(ev("m.room.create", ALICE, {"creator": ALICE}, ""), {}, V10)


def test_creator_first_join() -> None:
    create = ev("m.room.create", ALICE, {"room_version": "11"}, "")
    state = {("m.room.create", ""): create}
    join = {**member(ALICE, "join"), "prev_events": [create["event_id"]]}
    assert allowed(join, state)
    bob = {**member(BOB, "join"), "prev_events": [create["event_id"]]}
    assert not allowed(bob, state)


def test_requires_create() -> None:
    assert not allowed(ev("m.room.message", ALICE, {}), {})


def test_invite_only_join() -> None:
    state = base_state("invite")
    assert not allowed(member(BOB, "join"), state)
    state[("m.room.member", BOB)] = member(BOB, "invite", sender=ALICE)
    assert allowed(member(BOB, "join"), state)
    assert not allowed(member(BOB, "join", sender=ALICE), state)  # on behalf of someone else


def test_public_join_and_ban() -> None:
    state = base_state("public")
    assert allowed(member(BOB, "join"), state)
    state[("m.room.member", BOB)] = member(BOB, "ban", sender=ALICE)
    assert not allowed(member(BOB, "join"), state)


def test_restricted_join() -> None:
    state = base_state("restricted")
    assert not allowed(member(BOB, "join"), state)
    via = member(BOB, "join", join_authorised_via_users_server=ALICE)
    assert allowed(via, state)
    via_bad = member(BOB, "join", join_authorised_via_users_server=CAROL)
    assert not allowed(via_bad, state)


def test_invite_rules() -> None:
    state = base_state(invite=50)
    assert allowed(member(BOB, "invite", sender=ALICE), state)
    state[("m.room.member", BOB)] = member(BOB, "join")
    # Bob (level 0) can't invite when invite level is 50
    assert not allowed(member(CAROL, "invite", sender=BOB), state)
    # Can't invite someone already joined
    assert not allowed(member(BOB, "invite", sender=ALICE), state)
    # Non-member can't invite
    assert not allowed(member(BOB, "invite", sender=CAROL), state)


def test_leave_kick_ban() -> None:
    state = base_state()
    state[("m.room.member", BOB)] = member(BOB, "join")
    assert allowed(member(BOB, "leave"), state)
    assert allowed(member(BOB, "leave", sender=ALICE), state)  # kick
    assert not allowed(member(ALICE, "leave", sender=BOB), state)  # bob can't kick alice
    assert allowed(member(BOB, "ban", sender=ALICE), state)
    assert not allowed(member(ALICE, "ban", sender=BOB), state)
    assert not allowed(member(CAROL, "leave"), state)  # never joined


def test_sender_must_be_joined() -> None:
    state = base_state()
    assert allowed(ev("m.room.message", ALICE, {"body": "hi"}), state)
    assert not allowed(ev("m.room.message", BOB, {"body": "hi"}), state)


def test_power_level_for_events() -> None:
    state = base_state()
    state[("m.room.member", BOB)] = member(BOB, "join")
    assert allowed(ev("m.room.message", BOB, {}), state)
    assert not allowed(ev("m.room.name", BOB, {"name": "x"}, ""), state)  # state_default 50
    assert allowed(ev("m.room.name", ALICE, {"name": "x"}, ""), state)


def test_user_state_keys() -> None:
    state = base_state(state_default=0)
    state[("m.room.member", BOB)] = member(BOB, "join")
    assert allowed(ev("com.example.thing", BOB, {}, BOB), state)
    assert not allowed(ev("com.example.thing", BOB, {}, ALICE), state)


def test_power_levels_changes() -> None:
    state = base_state()
    state[("m.room.member", BOB)] = member(BOB, "join")
    pl = state[("m.room.power_levels", "")]["content"]
    # Alice can promote Bob to 50
    assert allowed(
        ev("m.room.power_levels", ALICE, {**pl, "users": {ALICE: 100, BOB: 50}}, ""), state
    )
    # Alice can't raise someone above her own level
    assert not allowed(
        ev("m.room.power_levels", ALICE, {**pl, "users": {ALICE: 100, BOB: 101}}, ""), state
    )
    # Moderator Bob can't demote Alice
    state[("m.room.power_levels", "")] = ev(
        "m.room.power_levels", ALICE, {"users": {ALICE: 100, BOB: 100}}, ""
    )
    state[("m.room.power_levels", "")]["content"]["users"][BOB] = 50
    state[("m.room.power_levels", "")]["content"]["state_default"] = 50
    pl = state[("m.room.power_levels", "")]["content"]
    assert not allowed(
        ev("m.room.power_levels", BOB, {**pl, "users": {ALICE: 0, BOB: 50}}, ""), state
    )
    # v10+: string levels rejected
    assert not allowed(ev("m.room.power_levels", ALICE, {**pl, "ban": "50"}, ""), state)
    # invalid user IDs rejected
    assert not allowed(ev("m.room.power_levels", ALICE, {**pl, "users": {"nope": 1}}, ""), state)


def test_knock() -> None:
    state = base_state("knock")
    assert allowed(member(BOB, "knock"), state)
    assert not allowed(member(BOB, "knock", sender=ALICE), state)
    assert not allowed(member(BOB, "knock"), base_state("public"))


def test_third_party_invite_rejected() -> None:
    state = base_state()
    assert not allowed(member(BOB, "invite", sender=ALICE, third_party_invite={}), state)


def test_power_level_defaults_without_pl_event() -> None:
    create = ev("m.room.create", ALICE, {"room_version": "11"}, "")
    state = {("m.room.create", ""): create}
    assert get_user_power_level(state, ALICE, V11) == 100
    assert get_user_power_level(state, BOB, V11) == 0
    v10_create = ev("m.room.create", ALICE, {"creator": BOB}, "")
    assert get_user_power_level({("m.room.create", ""): v10_create}, BOB, V10) == 100


def test_auth_types() -> None:
    join = member(BOB, "join", join_authorised_via_users_server=ALICE)
    assert auth_types_for_event(join, V11) == {
        ("m.room.create", ""),
        ("m.room.power_levels", ""),
        ("m.room.member", BOB),
        ("m.room.join_rules", ""),
        ("m.room.member", ALICE),
    }
    assert auth_types_for_event(ev("m.room.create", ALICE, {}, ""), V11) == set()


@pytest.mark.parametrize("membership", ["nonsense", None])
def test_invalid_membership(membership: Any) -> None:
    assert not allowed(ev("m.room.member", BOB, {"membership": membership}, BOB), base_state())
