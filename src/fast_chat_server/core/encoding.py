"""Unpadded base64, as used throughout the Matrix spec."""

from __future__ import annotations

import base64


def encode_base64(data: bytes, *, urlsafe: bool = False) -> str:
    """Encode bytes as unpadded base64 (standard or URL-safe alphabet)."""
    encoded = base64.urlsafe_b64encode(data) if urlsafe else base64.b64encode(data)
    return encoded.rstrip(b"=").decode("ascii")


def decode_base64(data: str) -> bytes:
    """Decode unpadded (or padded) base64 in either alphabet.

    The spec asks implementations to accept both alphabets and padded input.
    """
    raw = data.rstrip("=")
    if len(raw) % 4 == 1:
        raise ValueError("invalid base64 length")
    raw += "=" * (-len(raw) % 4)
    if "-" in raw or "_" in raw:
        return base64.urlsafe_b64decode(raw)
    return base64.b64decode(raw, validate=True)
