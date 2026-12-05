"""Event authorization rules (spec: Room Versions → "Authorization rules").

Implemented for room versions 3-11, including restricted and knock joins and the
``m.room.aliases`` rule of versions 1-5.
Third-party invites are rejected (not supported in v1). Signature checks for
``join_authorised_via_users_server`` happen at the federation layer, not here.

``auth_state`` maps ``(type, state_key)`` to event dicts. It must contain the
events selected by :func:`auth_types_for_event` that exist in the room.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fast_chat_server.core.ids import InvalidIdError, UserID
from fast_chat_server.core.room_versions import KNOWN_ROOM_VERSIONS, RoomVersion

StateKey = tuple[str, str]
StateMap = Mapping[StateKey, Mapping[str, Any]]

CREATE = ("m.room.create", "")
POWER_LEVELS = ("m.room.power_levels", "")
JOIN_RULES = ("m.room.join_rules", "")

MEMBERSHIPS = frozenset({"join", "invite", "leave", "ban", "knock"})


class AuthError(Exception):
    """The event is not allowed by the authorization rules."""


def _server_of(identifier: str) -> str:
    return identifier.split(":", 1)[1] if ":" in identifier else ""


def auth_types_for_event(event: Mapping[str, Any], version: RoomVersion) -> set[StateKey]:
    """State that an event's ``auth_events`` must reference (spec: "Auth events selection")."""
    if event["type"] == "m.room.create":
        return set()
    types: set[StateKey] = {CREATE, POWER_LEVELS, ("m.room.member", event["sender"])}
    if event["type"] == "m.room.member":
        target = event.get("state_key")
        content = event.get("content", {})
        membership = content.get("membership")
        if isinstance(target, str):
            types.add(("m.room.member", target))
        if membership in ("join", "invite", "knock"):
            types.add(JOIN_RULES)
        if membership == "join" and version.restricted_join_rule:
            via = content.get("join_authorised_via_users_server")
            if isinstance(via, str):
                types.add(("m.room.member", via))
    return types


def _as_int(value: Any, version: RoomVersion) -> int:
    if isinstance(value, bool):
        raise AuthError("power level values must be integers")
    if isinstance(value, int):
        return value
    if not version.integer_power_levels and isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            pass
    raise AuthError(f"invalid power level value: {value!r}")


def _creator(state: StateMap, version: RoomVersion) -> str | None:
    create = state.get(CREATE)
    if create is None:
        return None
    if version.implicit_room_creator:
        return str(create["sender"])
    creator = create.get("content", {}).get("creator")
    return str(creator) if creator is not None else None


def get_user_power_level(state: StateMap, user_id: str, version: RoomVersion) -> int:
    pl = state.get(POWER_LEVELS)
    if pl is None:
        return 100 if user_id == _creator(state, version) else 0
    content = pl.get("content", {})
    users = content.get("users", {})
    if isinstance(users, Mapping) and user_id in users:
        return _as_int(users[user_id], version)
    return _as_int(content.get("users_default", 0), version)


def get_named_level(state: StateMap, name: str, version: RoomVersion) -> int:
    """ban / kick / redact / invite levels."""
    pl = state.get(POWER_LEVELS)
    default = 0 if name == "invite" else 50
    if pl is None:
        return default
    return _as_int(pl.get("content", {}).get(name, default), version)


def get_send_level(state: StateMap, event_type: str, is_state: bool, version: RoomVersion) -> int:
    pl = state.get(POWER_LEVELS)
    if pl is None:
        return 0
    content = pl.get("content", {})
    events = content.get("events", {})
    if isinstance(events, Mapping) and event_type in events:
        return _as_int(events[event_type], version)
    if is_state:
        return _as_int(content.get("state_default", 50), version)
    return _as_int(content.get("events_default", 0), version)


def _membership(state: StateMap, user_id: str) -> str | None:
    event = state.get(("m.room.member", user_id))
    if event is None:
        return None
    membership = event.get("content", {}).get("membership")
    return membership if isinstance(membership, str) else None


def check_auth_rules(event: Mapping[str, Any], auth_state: StateMap, version: RoomVersion) -> None:
    """Raise :class:`AuthError` unless ``event`` passes the authorization rules."""
    event_type = event.get("type")
    sender = event.get("sender")
    if not isinstance(event_type, str) or not isinstance(sender, str):
        raise AuthError("event has no type or sender")
    content = event.get("content")
    if not isinstance(content, Mapping):
        raise AuthError("content must be an object")

    # 1. m.room.create
    if event_type == "m.room.create":
        if event.get("prev_events"):
            raise AuthError("create event must have no prev_events")
        if _server_of(str(event.get("room_id", ""))) != _server_of(sender):
            raise AuthError("room ID domain must match the creator's domain")
        room_version = content.get("room_version", "1")
        if room_version not in KNOWN_ROOM_VERSIONS:
            raise AuthError(f"unknown room version {room_version}")
        if not version.implicit_room_creator and "creator" not in content:
            raise AuthError("create event must have a creator")
        return

    # 2. There must be a create event.
    create = auth_state.get(CREATE)
    if create is None:
        raise AuthError("no m.room.create event in auth events")
    if create.get("content", {}).get("m.federate", True) is False and _server_of(
        sender
    ) != _server_of(str(create["sender"])):
        raise AuthError("room is not federated")

    # Room versions 1-5: m.room.aliases is the sending server's own list.
    if event_type == "m.room.aliases" and version.special_case_aliases:
        state_key = event.get("state_key")
        if not isinstance(state_key, str):
            raise AuthError("m.room.aliases needs a state_key")
        if state_key != _server_of(sender):
            raise AuthError("m.room.aliases state_key must be the sender's server")
        return

    # 3. m.room.member
    if event_type == "m.room.member":
        _check_membership(event, content, auth_state, version)
        return

    # 4. The sender must be joined.
    if _membership(auth_state, sender) != "join":
        raise AuthError(f"{sender} is not joined to the room")

    # 5. Third-party invites are not supported.
    if event_type == "m.room.third_party_invite":
        raise AuthError("third-party invites are not supported")

    # 6. Sender power level must meet the event's required level.
    is_state = event.get("state_key") is not None
    sender_level = get_user_power_level(auth_state, sender, version)
    if sender_level < get_send_level(auth_state, event_type, is_state, version):
        raise AuthError(f"{sender} does not have enough power to send {event_type}")

    # 7. State keys starting with '@' are reserved for the matching user.
    state_key = event.get("state_key")
    if isinstance(state_key, str) and state_key.startswith("@") and state_key != sender:
        raise AuthError("state_key starting with '@' must match the sender")

    # 8. m.room.power_levels
    if event_type == "m.room.power_levels":
        _check_power_levels(content, auth_state, sender, sender_level, version)


def _check_membership(
    event: Mapping[str, Any],
    content: Mapping[str, Any],
    state: StateMap,
    version: RoomVersion,
) -> None:
    sender = str(event["sender"])
    target = event.get("state_key")
    membership = content.get("membership")
    if not isinstance(target, str) or membership not in MEMBERSHIPS:
        raise AuthError("member event needs a state_key and a valid membership")
    try:
        UserID.parse(target)
    except InvalidIdError as exc:
        raise AuthError(str(exc)) from None
    if "third_party_invite" in content:
        raise AuthError("third-party invites are not supported")

    target_membership = _membership(state, target)
    sender_membership = _membership(state, sender)
    join_rule_event = state.get(JOIN_RULES)
    join_rule = (
        join_rule_event.get("content", {}).get("join_rule", "invite")
        if join_rule_event
        else "invite"
    )

    if membership == "join":
        # The creator's first join directly after the create event.
        prev = event.get("prev_events") or []
        create = state[CREATE]
        create_id = create.get("event_id")
        if len(prev) == 1 and prev[0] == create_id and target == _creator(state, version):
            return
        if sender != target:
            raise AuthError("cannot join on behalf of another user")
        if target_membership == "ban":
            raise AuthError(f"{target} is banned")
        if join_rule in ("invite", "knock"):
            if target_membership in ("join", "invite"):
                return
            raise AuthError("room is invite-only")
        if join_rule == "restricted" or (
            join_rule == "knock_restricted" and version.knock_restricted
        ):
            if not version.restricted_join_rule:
                raise AuthError("restricted joins are not supported in this room version")
            if target_membership in ("join", "invite"):
                return
            via = content.get("join_authorised_via_users_server")
            if not isinstance(via, str) or _membership(state, via) != "join":
                raise AuthError("restricted join needs an authorising joined user")
            if get_user_power_level(state, via, version) < get_named_level(
                state, "invite", version
            ):
                raise AuthError("authorising user cannot invite")
            return
        if join_rule == "public":
            return
        raise AuthError(f"cannot join a room with join rule {join_rule!r}")

    if membership == "invite":
        if sender_membership != "join":
            raise AuthError("inviter is not joined")
        if target_membership in ("join", "ban"):
            raise AuthError(f"{target} is already joined or banned")
        if get_user_power_level(state, sender, version) >= get_named_level(
            state, "invite", version
        ):
            return
        raise AuthError("not enough power to invite")

    if membership == "leave":
        if sender == target:
            if target_membership in ("invite", "join", "knock"):
                return
            raise AuthError("not in the room")
        if sender_membership != "join":
            raise AuthError("sender is not joined")
        sender_level = get_user_power_level(state, sender, version)
        if target_membership == "ban" and sender_level < get_named_level(state, "ban", version):
            raise AuthError("not enough power to unban")
        if (
            sender_level >= get_named_level(state, "kick", version)
            and get_user_power_level(state, target, version) < sender_level
        ):
            return
        raise AuthError("not enough power to kick")

    if membership == "ban":
        if sender_membership != "join":
            raise AuthError("sender is not joined")
        sender_level = get_user_power_level(state, sender, version)
        if (
            sender_level >= get_named_level(state, "ban", version)
            and get_user_power_level(state, target, version) < sender_level
        ):
            return
        raise AuthError("not enough power to ban")

    # knock
    if not version.knock:
        raise AuthError("knocking is not supported in this room version")
    allowed_rules = {"knock"} | ({"knock_restricted"} if version.knock_restricted else set())
    if join_rule not in allowed_rules:
        raise AuthError("room does not allow knocking")
    if sender != target:
        raise AuthError("cannot knock on behalf of another user")
    if target_membership in ("ban", "invite", "join"):
        raise AuthError("cannot knock in the current membership state")


_LEVEL_FIELDS = (
    "users_default",
    "events_default",
    "state_default",
    "ban",
    "redact",
    "kick",
    "invite",
)


def _check_power_levels(
    content: Mapping[str, Any],
    state: StateMap,
    sender: str,
    sender_level: int,
    version: RoomVersion,
) -> None:
    # Validate the new content.
    for field in _LEVEL_FIELDS:
        if field in content:
            _as_int(content[field], version)
    for mapping_field in ("events", "users"):
        value = content.get(mapping_field, {})
        if not isinstance(value, Mapping):
            raise AuthError(f"{mapping_field} must be an object")
        for key, level in value.items():
            _as_int(level, version)
            if mapping_field == "users":
                try:
                    UserID.parse(key)
                except InvalidIdError:
                    raise AuthError(f"invalid user ID in power levels: {key}") from None
    notifications = content.get("notifications", {})
    if isinstance(notifications, Mapping) and version.integer_power_levels:
        for level in notifications.values():
            _as_int(level, version)

    previous = state.get(POWER_LEVELS)
    if previous is None:
        return
    old = previous.get("content", {})

    def changed(old_value: Any, new_value: Any) -> None:
        old_level = None if old_value is None else _as_int(old_value, version)
        new_level = None if new_value is None else _as_int(new_value, version)
        if old_level == new_level:
            return
        if (old_level is not None and old_level > sender_level) or (
            new_level is not None and new_level > sender_level
        ):
            raise AuthError("cannot change a power level above your own")

    for field in _LEVEL_FIELDS:
        changed(old.get(field), content.get(field))

    old_events, new_events = old.get("events", {}) or {}, content.get("events", {}) or {}
    for key in set(old_events) | set(new_events):
        changed(old_events.get(key), new_events.get(key))

    old_users, new_users = old.get("users", {}) or {}, content.get("users", {}) or {}
    for user in set(old_users) | set(new_users):
        old_value, new_value = old_users.get(user), new_users.get(user)
        old_level = None if old_value is None else _as_int(old_value, version)
        new_level = None if new_value is None else _as_int(new_value, version)
        if old_level == new_level:
            continue
        if user != sender and old_level is not None and old_level >= sender_level:
            raise AuthError("cannot change the power level of a user at or above your level")
        if new_level is not None and new_level > sender_level:
            raise AuthError("cannot raise a power level above your own")
