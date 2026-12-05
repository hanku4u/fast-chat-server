"""Event content hashes, reference hashes and event IDs (spec: "Signing events")."""

from __future__ import annotations

import copy
import hashlib
from typing import Any

from fast_chat_server.core.canonical_json import encode_canonical_json
from fast_chat_server.core.encoding import decode_base64, encode_base64
from fast_chat_server.core.redaction import redact_event
from fast_chat_server.core.room_versions import EventFormat, RoomVersion
from fast_chat_server.core.signing import SigningKey, sign_json


class HashMismatchError(ValueError):
    pass


def compute_content_hash(event: dict[str, Any], *, strict: bool = True) -> bytes:
    """SHA-256 over the event without ``unsigned``, ``signatures`` and ``hashes``."""
    stripped = {k: v for k, v in event.items() if k not in ("unsigned", "signatures", "hashes")}
    return hashlib.sha256(encode_canonical_json(stripped, strict=strict)).digest()


def add_content_hash(event: dict[str, Any], version: RoomVersion) -> dict[str, Any]:
    hashed = copy.deepcopy(event)
    digest = compute_content_hash(event, strict=version.strict_canonicaljson)
    hashed["hashes"] = {"sha256": encode_base64(digest)}
    return hashed


def check_content_hash(event: dict[str, Any], version: RoomVersion) -> None:
    """Raise :class:`HashMismatchError` if the event's sha256 content hash is wrong.

    A mismatch means the event must be redacted before use, not rejected outright.
    """
    try:
        expected = decode_base64(event["hashes"]["sha256"])
    except (KeyError, TypeError, ValueError):
        raise HashMismatchError("missing or malformed sha256 content hash") from None
    if compute_content_hash(event, strict=version.strict_canonicaljson) != expected:
        raise HashMismatchError("content hash does not match")


def compute_reference_hash(event: dict[str, Any], version: RoomVersion) -> bytes:
    """SHA-256 over the redacted event without ``signatures``, ``unsigned`` and ``age_ts``."""
    redacted = redact_event(event, version)
    for key in ("signatures", "unsigned", "age_ts"):
        redacted.pop(key, None)
    return hashlib.sha256(
        encode_canonical_json(redacted, strict=version.strict_canonicaljson)
    ).digest()


def compute_event_id(event: dict[str, Any], version: RoomVersion) -> str:
    """Event ID for room versions 3+ (derived from the reference hash)."""
    if version.event_format is EventFormat.V1:
        raise ValueError("room versions 1 and 2 use server-assigned event IDs")
    digest = compute_reference_hash(event, version)
    return "$" + encode_base64(digest, urlsafe=version.event_format is EventFormat.V3)


def sign_event(
    event: dict[str, Any], server_name: str, key: SigningKey, version: RoomVersion
) -> dict[str, Any]:
    """Sign an event: the signature covers the *redacted* event, then is copied over."""
    redacted_signed = sign_json(
        redact_event(event, version), server_name, key, strict=version.strict_canonicaljson
    )
    signed = copy.deepcopy(event)
    signed["signatures"] = redacted_signed["signatures"]
    return signed


def hash_and_sign_event(
    event: dict[str, Any], server_name: str, key: SigningKey, version: RoomVersion
) -> dict[str, Any]:
    """Add the content hash, then sign. This is the order the spec requires."""
    return sign_event(add_content_hash(event, version), server_name, key, version)
