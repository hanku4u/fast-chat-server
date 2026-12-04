"""The redaction algorithm (spec: "Redactions", per room version).

``redact_event`` returns the copy of an event that is kept after a redaction.
It is also the input to the reference hash and to event signing.
"""

from __future__ import annotations

import copy
from typing import Any

from fast_chat_server.core.room_versions import RoomVersion

_TOP_LEVEL_KEYS = frozenset(
    {
        "event_id",
        "type",
        "room_id",
        "sender",
        "state_key",
        "content",
        "hashes",
        "signatures",
        "depth",
        "prev_events",
        "auth_events",
        "origin_server_ts",
    }
)
# Removed from the allowlist in room version 11 (MSC2176).
_PRE_V11_TOP_LEVEL_KEYS = frozenset({"origin", "membership", "prev_state"})


def _allowed_content_keys(event_type: str, version: RoomVersion) -> set[str] | None:
    """Content keys to keep, or ``None`` to keep the whole content."""
    if event_type == "m.room.member":
        keys = {"membership"}
        if version.join_authorised_via_redaction:
            keys.add("join_authorised_via_users_server")
        return keys
    if event_type == "m.room.create":
        return None if version.v11_redaction_rules else {"creator"}
    if event_type == "m.room.join_rules":
        keys = {"join_rule"}
        if version.restricted_join_rule:
            keys.add("allow")
        return keys
    if event_type == "m.room.power_levels":
        keys = {
            "ban",
            "events",
            "events_default",
            "kick",
            "redact",
            "state_default",
            "users",
            "users_default",
        }
        if version.v11_redaction_rules:
            keys.add("invite")
        return keys
    if event_type == "m.room.aliases" and version.special_case_aliases:
        return {"aliases"}
    if event_type == "m.room.history_visibility":
        return {"history_visibility"}
    if event_type == "m.room.redaction" and version.v11_redaction_rules:
        return {"redacts"}
    return set()


def redact_event(event: dict[str, Any], version: RoomVersion) -> dict[str, Any]:
    """Return the redacted form of ``event`` (a new dict; the input is not modified)."""
    allowed_top = set(_TOP_LEVEL_KEYS)
    if not version.v11_redaction_rules:
        allowed_top |= _PRE_V11_TOP_LEVEL_KEYS

    redacted = {k: copy.deepcopy(v) for k, v in event.items() if k in allowed_top}

    content = event.get("content")
    if not isinstance(content, dict):
        content = {}
    allowed_content = _allowed_content_keys(str(event.get("type", "")), version)
    if allowed_content is None:
        new_content = copy.deepcopy(content)
    else:
        new_content = {k: copy.deepcopy(v) for k, v in content.items() if k in allowed_content}

    # v11 (MSC3821): keep third_party_invite.signed on membership events. A
    # third_party_invite object without "signed" is kept as {} (matches Synapse,
    # so reference hashes agree across implementations).
    if (
        version.v11_redaction_rules
        and event.get("type") == "m.room.member"
        and isinstance(content.get("third_party_invite"), dict)
    ):
        tpi = content["third_party_invite"]
        new_content["third_party_invite"] = (
            {"signed": copy.deepcopy(tpi["signed"])} if "signed" in tpi else {}
        )

    redacted["content"] = new_content
    return redacted
