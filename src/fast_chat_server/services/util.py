from __future__ import annotations

import time
from typing import Any


def now_ms() -> int:
    return int(time.time() * 1000)


LIKE_ESCAPE = "\\"


def contains_pattern(term: str) -> str:
    """A LIKE pattern matching ``term`` anywhere, with ``%`` and ``_`` taken literally.

    Use it with ``escape=LIKE_ESCAPE``.
    """
    escaped = (
        term.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    return f"%{escaped}%"


def int_param(value: Any, name: str, default: int) -> int:
    """An integer request parameter (JSON number or numeric string), else 400."""
    from fast_chat_server.errors import ErrCode, MatrixError

    if value is None:
        return default
    if isinstance(value, bool):
        raise MatrixError(400, ErrCode.INVALID_PARAM, f"{name} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise MatrixError(400, ErrCode.INVALID_PARAM, f"{name} must be an integer") from None
