"""Matrix identifier grammar (spec appendix "Identifier Grammar")."""

from __future__ import annotations

import ipaddress
import re
import secrets
import string
from dataclasses import dataclass

MAX_ID_LENGTH = 255  # bytes, for user IDs, room IDs, aliases and event IDs

_DNS_NAME = re.compile(r"^[A-Za-z0-9\-.]{1,255}$")
_PORT = re.compile(r"^[0-9]{1,5}$")
# Localparts this server will create.
_LOCALPART_STRICT = re.compile(r"^[a-z0-9._=\-/+]+$")
# Historical localparts that must still be accepted from remote servers:
# any printable ASCII except ':' (and space).
_LOCALPART_HISTORICAL = re.compile(r"^[\x21-\x39\x3b-\x7e]+$")
_OPAQUE_ALPHABET = string.ascii_letters + string.digits


class InvalidIdError(ValueError):
    pass


def parse_server_name(server_name: str) -> tuple[str, int | None]:
    """Split a server name into (host, port), validating both. Raises InvalidIdError."""
    if not server_name:
        raise InvalidIdError("empty server name")
    if server_name.startswith("["):
        end = server_name.find("]")
        if end == -1:
            raise InvalidIdError(f"invalid IPv6 literal: {server_name}")
        host, rest = server_name[: end + 1], server_name[end + 1 :]
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            raise InvalidIdError(f"invalid IPv6 literal: {server_name}") from None
    else:
        host, sep, port_part = server_name.partition(":")
        rest = sep + port_part
        if not _DNS_NAME.match(host):
            raise InvalidIdError(f"invalid server name: {server_name}")
    port: int | None = None
    if rest:
        if not rest.startswith(":") or not _PORT.match(rest[1:]):
            raise InvalidIdError(f"invalid port in server name: {server_name}")
        port = int(rest[1:])
        if not 0 < port < 65536:
            raise InvalidIdError(f"port out of range: {server_name}")
    return host, port


def is_valid_server_name(server_name: str) -> bool:
    try:
        parse_server_name(server_name)
    except InvalidIdError:
        return False
    return True


def _split(sigil: str, value: str) -> tuple[str, str]:
    if len(value.encode("utf-8")) > MAX_ID_LENGTH:
        raise InvalidIdError(f"identifier longer than {MAX_ID_LENGTH} bytes")
    if not value.startswith(sigil):
        raise InvalidIdError(f"identifier must start with {sigil!r}: {value}")
    local, sep, server = value[1:].partition(":")
    if not sep or not local:
        raise InvalidIdError(f"identifier must look like {sigil}local:server: {value}")
    parse_server_name(server)
    return local, server


@dataclass(frozen=True, slots=True)
class UserID:
    localpart: str
    server_name: str

    @classmethod
    def parse(cls, value: str, *, strict: bool = False) -> UserID:
        """Parse a user ID. ``strict`` applies the rules for newly created local users."""
        local, server = _split("@", value)
        pattern = _LOCALPART_STRICT if strict else _LOCALPART_HISTORICAL
        if not pattern.match(local):
            raise InvalidIdError(f"invalid user localpart: {value}")
        return cls(local, server)

    def __str__(self) -> str:
        return f"@{self.localpart}:{self.server_name}"


@dataclass(frozen=True, slots=True)
class RoomID:
    opaque: str
    server_name: str

    @classmethod
    def parse(cls, value: str) -> RoomID:
        local, server = _split("!", value)
        return cls(local, server)

    @classmethod
    def generate(cls, server_name: str) -> RoomID:
        return cls(random_string(18), server_name)

    def __str__(self) -> str:
        return f"!{self.opaque}:{self.server_name}"


@dataclass(frozen=True, slots=True)
class RoomAlias:
    alias: str
    server_name: str

    @classmethod
    def parse(cls, value: str) -> RoomAlias:
        local, server = _split("#", value)
        return cls(local, server)

    def __str__(self) -> str:
        return f"#{self.alias}:{self.server_name}"


def validate_event_id(value: str) -> None:
    """Event IDs for room v3+ are '$' + base64; v1/v2 are '$opaque:server'. Both accepted."""
    if not value.startswith("$") or len(value) < 2:
        raise InvalidIdError(f"invalid event ID: {value}")
    if len(value.encode("utf-8")) > MAX_ID_LENGTH:
        raise InvalidIdError("event ID too long")


def normalize_localpart(name: str) -> str:
    """Map an external username (e.g. a GitLab username) to a valid strict localpart.

    Lowercases and replaces disallowed characters with '_'. Callers must still
    handle collisions.
    """
    lowered = name.strip().lower()
    out = "".join(c if _LOCALPART_STRICT.match(c) else "_" for c in lowered)
    if not out:
        raise InvalidIdError("cannot derive a localpart from an empty name")
    return out


def random_string(length: int) -> str:
    return "".join(secrets.choice(_OPAQUE_ALPHABET) for _ in range(length))
