"""Ed25519 signing of JSON objects (spec appendix "Signing JSON").

Signing key files use the same one-line format as Synapse and other homeservers
(``ed25519 <version> <unpadded-base64 seed>``), so keys can be moved between
implementations.
"""

from __future__ import annotations

import copy
import os
import secrets
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nacl.exceptions
import nacl.signing

from fast_chat_server.core.canonical_json import CanonicalJSONError, encode_canonical_json
from fast_chat_server.core.encoding import decode_base64, encode_base64

ED25519 = "ed25519"
_VERSION_ALPHABET = string.ascii_letters + string.digits + "_"


class SignatureError(ValueError):
    """A signature is missing, malformed or does not verify."""


@dataclass(frozen=True, slots=True)
class VerifyKey:
    version: str
    key: nacl.signing.VerifyKey

    @property
    def key_id(self) -> str:
        return f"{ED25519}:{self.version}"

    @property
    def public_base64(self) -> str:
        return encode_base64(bytes(self.key))

    @classmethod
    def from_base64(cls, key_id: str, public: str) -> VerifyKey:
        algorithm, _, version = key_id.partition(":")
        if algorithm != ED25519 or not version:
            raise SignatureError(f"unsupported key id: {key_id}")
        try:
            return cls(version=version, key=nacl.signing.VerifyKey(decode_base64(public)))
        except (ValueError, nacl.exceptions.ValueError) as exc:
            raise SignatureError(f"invalid public key for {key_id}") from exc


@dataclass(frozen=True, slots=True)
class SigningKey:
    version: str
    key: nacl.signing.SigningKey

    @property
    def key_id(self) -> str:
        return f"{ED25519}:{self.version}"

    @property
    def verify_key(self) -> VerifyKey:
        return VerifyKey(version=self.version, key=self.key.verify_key)

    def sign(self, message: bytes) -> str:
        return encode_base64(self.key.sign(message).signature)

    # --- serialization ---------------------------------------------------------

    def to_line(self) -> str:
        return f"{ED25519} {self.version} {encode_base64(bytes(self.key))}"

    @classmethod
    def from_line(cls, line: str) -> SigningKey:
        parts = line.strip().split()
        if len(parts) != 3 or parts[0] != ED25519:
            raise ValueError("signing key must look like 'ed25519 <version> <base64 seed>'")
        return cls.from_seed(parts[1], parts[2])

    @classmethod
    def from_seed(cls, version: str, seed_base64: str) -> SigningKey:
        seed = decode_base64(seed_base64)
        if len(seed) != 32:
            raise ValueError("ed25519 seed must be 32 bytes")
        return cls(version=version, key=nacl.signing.SigningKey(seed))

    @classmethod
    def generate(cls, version: str | None = None) -> SigningKey:
        if version is None:
            version = "a_" + "".join(secrets.choice(_VERSION_ALPHABET) for _ in range(4))
        return cls(version=version, key=nacl.signing.SigningKey.generate())


def load_or_create_signing_key(path: Path) -> SigningKey:
    """Load the signing key at ``path``, creating it (mode 0600) if it doesn't exist."""
    if path.exists():
        return SigningKey.from_line(path.read_text())
    key = SigningKey.generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key.to_line() + "\n")
    return key


def _signable_bytes(obj: dict[str, Any], *, strict: bool = True) -> bytes:
    stripped = {k: v for k, v in obj.items() if k not in ("signatures", "unsigned")}
    return encode_canonical_json(stripped, strict=strict)


def sign_json(
    obj: dict[str, Any], server_name: str, key: SigningKey, *, strict: bool = True
) -> dict[str, Any]:
    """Return a copy of ``obj`` with a signature from ``server_name``/``key`` added.

    Existing signatures and the ``unsigned`` section are kept but not signed.
    ``strict=False`` allows floats and large integers (events in room versions 1-5).
    """
    signature = key.sign(_signable_bytes(obj, strict=strict))
    signed = copy.deepcopy(obj)
    signatures = signed.setdefault("signatures", {})
    signatures.setdefault(server_name, {})[key.key_id] = signature
    return signed


def verify_signed_json(
    obj: dict[str, Any], server_name: str, verify_key: VerifyKey, *, strict: bool = True
) -> None:
    """Check ``obj`` carries a valid signature by ``server_name`` with ``verify_key``.

    Raises :class:`SignatureError` otherwise.
    """
    try:
        signature_b64 = obj["signatures"][server_name][verify_key.key_id]
    except (KeyError, TypeError):
        raise SignatureError(f"missing signature for {server_name} {verify_key.key_id}") from None
    if not isinstance(signature_b64, str):
        raise SignatureError("signature must be a string")
    try:
        signature = decode_base64(signature_b64)
        verify_key.key.verify(_signable_bytes(obj, strict=strict), signature)
    except CanonicalJSONError as exc:
        raise SignatureError(f"cannot check the signature: {exc}") from exc
    except (ValueError, nacl.exceptions.BadSignatureError) as exc:
        raise SignatureError(f"invalid signature for {server_name} {verify_key.key_id}") from exc
