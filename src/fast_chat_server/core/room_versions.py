"""Room version definitions.

Each room version fixes the event format, the redaction algorithm, the auth
rules and the state resolution algorithm. Older versions are described here so
events from them can be hashed, redacted and checked, but new rooms are only
created with versions in ``CREATABLE_ROOM_VERSIONS``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class EventFormat(Enum):
    V1 = 1  # room v1-v2: server-chosen event_id, prev/auth events are [id, hashes] pairs
    V2 = 2  # room v3: event_id = '$' + standard base64 of the reference hash
    V3 = 3  # room v4+: event_id = '$' + URL-safe base64 of the reference hash


class StateResAlgorithm(Enum):
    V1 = 1
    V2 = 2


class Stability(Enum):
    STABLE = "stable"
    UNSTABLE = "unstable"


@dataclass(frozen=True, slots=True)
class RoomVersion:
    identifier: str
    stability: Stability
    event_format: EventFormat
    state_res: StateResAlgorithm
    # v5+: enforce validity periods of signing keys.
    enforce_key_validity: bool
    # v6+: strict canonical JSON (integer range, no floats) and other auth changes.
    strict_canonicaljson: bool
    # v1-v5: m.room.aliases has special redaction and auth handling.
    special_case_aliases: bool
    # v7+: knocking.
    knock: bool
    # v8+: restricted join rules (keeps join_rules.allow on redaction).
    restricted_join_rule: bool
    # v9+: keeps join_authorised_via_users_server on redaction.
    join_authorised_via_redaction: bool
    # v10+: knock_restricted join rule, integer-only power levels.
    knock_restricted: bool
    integer_power_levels: bool
    # v11+: redaction algorithm and creator changes (MSC2174, MSC2175, MSC2176, MSC3821, MSC3989).
    v11_redaction_rules: bool
    implicit_room_creator: bool
    redacts_in_content: bool


def _version(
    identifier: str,
    number: int,
) -> RoomVersion:
    return RoomVersion(
        identifier=identifier,
        stability=Stability.STABLE,
        event_format=(
            EventFormat.V1 if number <= 2 else EventFormat.V2 if number == 3 else EventFormat.V3
        ),
        state_res=StateResAlgorithm.V1 if number == 1 else StateResAlgorithm.V2,
        enforce_key_validity=number >= 5,
        strict_canonicaljson=number >= 6,
        special_case_aliases=number <= 5,
        knock=number >= 7,
        restricted_join_rule=number >= 8,
        join_authorised_via_redaction=number >= 9,
        knock_restricted=number >= 10,
        integer_power_levels=number >= 10,
        v11_redaction_rules=number >= 11,
        implicit_room_creator=number >= 11,
        redacts_in_content=number >= 11,
    )


KNOWN_ROOM_VERSIONS: dict[str, RoomVersion] = {str(n): _version(str(n), n) for n in range(1, 12)}

# Versions this server will create rooms with and fully support in Phase 1/2.
CREATABLE_ROOM_VERSIONS: frozenset[str] = frozenset({"10", "11"})
DEFAULT_ROOM_VERSION = "11"


class UnsupportedRoomVersionError(ValueError):
    pass


def get_room_version(identifier: str) -> RoomVersion:
    try:
        return KNOWN_ROOM_VERSIONS[identifier]
    except KeyError:
        raise UnsupportedRoomVersionError(identifier) from None
