"""State resolution, version 2 (spec: "Server-Server API → Room versions → State resolution v2").

Pure functions over events already loaded into memory. The caller passes every
event the algorithm may need: the events in the state sets and their full auth
chains. Rooms here are small (departments), so loading them is cheap.

Terms used below:

* state map: ``{(type, state_key): event_id}``
* event map: ``{event_id: event dict}``, with ``auth_events`` as lists of IDs
* rejected: IDs of events that failed authorisation. They never enter the
  resolved state and are never used as auth events.
"""

from __future__ import annotations

import heapq
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from fast_chat_server.core.auth_rules import (
    AuthError,
    auth_types_for_event,
    check_auth_rules,
    get_user_power_level,
)
from fast_chat_server.core.room_versions import RoomVersion

StateKey = tuple[str, str]
StateIds = dict[StateKey, str]
EventMap = Mapping[str, Mapping[str, Any]]


class MissingEventError(LookupError):
    """An event the algorithm needs was not in the event map."""


def _get(event_map: EventMap, event_id: str) -> Mapping[str, Any]:
    try:
        return event_map[event_id]
    except KeyError:
        raise MissingEventError(event_id) from None


def auth_chain(event_ids: Iterable[str], event_map: EventMap) -> set[str]:
    """The transitive auth events of ``event_ids`` (not including themselves)."""
    seen: set[str] = set()
    stack = [a for e in event_ids for a in _get(event_map, e).get("auth_events", [])]
    while stack:
        event_id = stack.pop()
        if event_id in seen:
            continue
        seen.add(event_id)
        event = event_map.get(event_id)
        if event is not None:  # a missing ancestor ends that branch
            stack.extend(event.get("auth_events", []))
    return seen


def is_power_event(event: Mapping[str, Any]) -> bool:
    key = (event.get("type"), event.get("state_key"))
    if key in (("m.room.power_levels", ""), ("m.room.join_rules", ""), ("m.room.create", "")):
        return True
    if event.get("type") == "m.room.member":
        membership = event.get("content", {}).get("membership")
        return membership in ("leave", "ban") and event.get("sender") != event.get("state_key")
    return False


def _auth_state(
    event: Mapping[str, Any], event_map: EventMap, rejected: Collection[str]
) -> dict[StateKey, Mapping[str, Any]]:
    state: dict[StateKey, Mapping[str, Any]] = {}
    for auth_id in event.get("auth_events", []):
        auth = event_map.get(auth_id)
        if auth is not None and auth_id not in rejected and "state_key" in auth:
            state[(auth["type"], auth["state_key"])] = auth
    return state


def _sender_power(
    event: Mapping[str, Any], event_map: EventMap, rejected: Collection[str], version: RoomVersion
) -> int:
    try:
        state: Any = _auth_state(event, event_map, rejected)
        return get_user_power_level(state, event["sender"], version)
    except (AuthError, TypeError, ValueError):
        return 0


def _reverse_topological_power_sort(
    event_ids: Collection[str], event_map: EventMap, rejected: Collection[str], version: RoomVersion
) -> list[str]:
    """Kahn's algorithm over the auth DAG: auth ancestors first; ties go to the
    sender with more power, then the earlier timestamp, then the smaller ID."""
    ids = set(event_ids)
    # edges: event → its auth events inside the set
    remaining = {e: {a for a in _get(event_map, e).get("auth_events", []) if a in ids} for e in ids}
    children: dict[str, set[str]] = {e: set() for e in ids}
    for event_id, parents in remaining.items():
        for parent in parents:
            children[parent].add(event_id)

    def key(event_id: str) -> tuple[int, int, str]:
        event = _get(event_map, event_id)
        power = _sender_power(event, event_map, rejected, version)
        return (-power, int(event.get("origin_server_ts", 0)), event_id)

    heap = [key(e) for e, parents in remaining.items() if not parents]
    heapq.heapify(heap)
    ordered: list[str] = []
    while heap:
        *_, event_id = heapq.heappop(heap)
        ordered.append(event_id)
        for child in children[event_id]:
            remaining[child].discard(event_id)
            if not remaining[child]:
                heapq.heappush(heap, key(child))
    return ordered


def _iterative_auth_checks(
    event_ids: Sequence[str],
    base: StateIds,
    event_map: EventMap,
    rejected: Collection[str],
    version: RoomVersion,
) -> StateIds:
    resolved = dict(base)
    for event_id in event_ids:
        event = _get(event_map, event_id)
        auth_state = _auth_state(event, event_map, rejected)
        for key in auth_types_for_event(event, version):
            current = resolved.get(key)
            if current is not None and current not in rejected and current in event_map:
                auth_state[key] = event_map[current]
        try:
            check_auth_rules(event, auth_state, version)
        except AuthError:
            continue
        resolved[(event["type"], event["state_key"])] = event_id
    return resolved


def _mainline_order(
    event_ids: Collection[str], power_levels_id: str | None, event_map: EventMap
) -> list[str]:
    def power_levels_of(event_id: str) -> str | None:
        for auth_id in _get(event_map, event_id).get("auth_events", []):
            auth = event_map.get(auth_id)
            if auth is not None and auth.get("type") == "m.room.power_levels":
                return str(auth_id)
        return None

    mainline: list[str] = []  # newest first
    current = power_levels_id
    while current is not None and current in event_map:
        mainline.append(current)
        current = power_levels_of(current)
    position = {event_id: i for i, event_id in enumerate(reversed(mainline))}

    def depth(event_id: str) -> int:
        current: str | None = event_id
        while current is not None and current in event_map:
            if current in position:
                return position[current] + 1
            current = power_levels_of(current)
        return 0

    def key(event_id: str) -> tuple[int, int, str]:
        event = _get(event_map, event_id)
        return (depth(event_id), int(event.get("origin_server_ts", 0)), event_id)

    return sorted(event_ids, key=key)


def resolve_state(
    state_sets: Sequence[Mapping[StateKey, str]],
    event_map: EventMap,
    version: RoomVersion,
    rejected: Collection[str] = frozenset(),
) -> StateIds:
    """Resolve several state maps into one (state resolution v2)."""
    if not state_sets:
        return {}
    if len(state_sets) == 1:
        return dict(state_sets[0])

    keys = set().union(*(s.keys() for s in state_sets))
    unconflicted: StateIds = {}
    conflicted: set[str] = set()
    for key in keys:
        values = {s.get(key) for s in state_sets}
        if len(values) == 1 and None not in values:
            unconflicted[key] = values.pop()  # type: ignore[assignment]
        else:
            conflicted.update(v for v in values if v is not None)
    if not conflicted:
        return unconflicted

    chains = [auth_chain(s.values(), event_map) | set(s.values()) for s in state_sets]
    auth_difference = set[str]().union(*chains) - set[str].intersection(*chains)
    full_conflicted = {
        e for e in conflicted | auth_difference if e in event_map and e not in rejected
    }

    power_events = {e for e in full_conflicted if is_power_event(event_map[e])}
    power_events |= auth_chain(power_events, event_map) & full_conflicted
    sorted_power = _reverse_topological_power_sort(power_events, event_map, rejected, version)
    partial = _iterative_auth_checks(sorted_power, unconflicted, event_map, rejected, version)
    partial.update(unconflicted)

    others = full_conflicted - power_events
    ordered = _mainline_order(others, partial.get(("m.room.power_levels", "")), event_map)
    resolved = _iterative_auth_checks(ordered, partial, event_map, rejected, version)
    resolved.update(unconflicted)
    return resolved
