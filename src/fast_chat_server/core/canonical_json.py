"""Canonical JSON (Matrix spec, appendix "Canonical JSON").

* Object keys sorted by Unicode code point.
* No insignificant whitespace.
* UTF-8 output; only the characters JSON requires are escaped.
* In strict mode (room versions 6+ and all non-event signing) integers must be
  in the range [-(2**53)+1, (2**53)-1] and floats are rejected.
"""

from __future__ import annotations

import json
from typing import Any

MAX_SAFE_INTEGER = 2**53 - 1
MIN_SAFE_INTEGER = -(2**53) + 1


class CanonicalJSONError(ValueError):
    """The value cannot be represented as canonical JSON."""


def _check(value: Any, *, strict: bool) -> None:
    # Iterative walk so deeply nested input can't exhaust the stack.
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, bool) or item is None or isinstance(item, str):
            continue
        if isinstance(item, int):
            if strict and not MIN_SAFE_INTEGER <= item <= MAX_SAFE_INTEGER:
                raise CanonicalJSONError(f"integer out of range: {item}")
        elif isinstance(item, float):
            if strict:
                raise CanonicalJSONError("floats are not allowed in canonical JSON")
            if item != item or item in (float("inf"), float("-inf")):
                raise CanonicalJSONError("NaN/Infinity are not valid JSON")
        elif isinstance(item, dict):
            for key, sub in item.items():
                if not isinstance(key, str):
                    raise CanonicalJSONError("object keys must be strings")
                stack.append(sub)
        elif isinstance(item, list | tuple):
            stack.extend(item)
        else:
            raise CanonicalJSONError(f"unsupported type: {type(item).__name__}")


def encode_canonical_json(value: Any, *, strict: bool = True) -> bytes:
    """Encode ``value`` as canonical JSON bytes."""
    _check(value, strict=strict)
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode("utf-8")
