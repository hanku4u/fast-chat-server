"""Matching SSO ``redirectUrl`` values against the configured allowlist.

A pattern is an absolute ``http``/``https`` URL. Its scheme, host and port must
match exactly (the host case-insensitively); ``*`` and the other ``fnmatch``
wildcards are allowed only after the host, so ``https://ui.example/*`` allows any
page on that origin and nothing else.
"""

from __future__ import annotations

import fnmatch
import re
from urllib.parse import SplitResult, urlsplit

_WILDCARDS = re.compile(r"[*?\[\]]")
# Characters that browsers and Python parse differently, or that have no place in
# a redirect URL.
_SUSPICIOUS = re.compile(r"[\\\s\x00-\x1f\x7f]")


def _origin(parts: SplitResult) -> tuple[str, str, int | None] | None:
    try:
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return parts.scheme, parts.hostname.lower(), port


def _rest(url: str, parts: SplitResult) -> str:
    """Everything after the host and port: path, query and fragment."""
    return url[len(f"{parts.scheme}://{parts.netloc}") :]


def check_redirect_pattern(pattern: str) -> None:
    """Raise ValueError for an allowlist entry that could match other origins."""
    if _SUSPICIOUS.search(pattern):
        raise ValueError(f"SSO redirect pattern {pattern!r} contains invalid characters")
    head, sep, _ = pattern.partition("://")
    if not sep:
        raise ValueError(f"SSO redirect pattern {pattern!r} must be an absolute http(s) URL")
    netloc = pattern[len(head) + 3 :].split("/", 1)[0]
    if _WILDCARDS.search(head) or _WILDCARDS.search(netloc):
        raise ValueError(
            f"SSO redirect pattern {pattern!r} has a wildcard in its scheme or host; "
            "wildcards are only allowed in the path (e.g. https://ui.example/*)"
        )
    if _origin(urlsplit(pattern)) is None:
        raise ValueError(f"SSO redirect pattern {pattern!r} must be an absolute http(s) URL")


def redirect_url_allowed(url: str, patterns: list[str]) -> bool:
    if not url or _SUSPICIOUS.search(url):
        return False
    parts = urlsplit(url)
    origin = _origin(parts)
    if origin is None:
        return False
    rest = _rest(url, parts)
    for pattern in patterns:
        pattern_parts = urlsplit(pattern)
        if _origin(pattern_parts) != origin:
            continue
        pattern_rest = _rest(pattern, pattern_parts)
        if rest == pattern_rest or fnmatch.fnmatchcase(rest, pattern_rest):
            return True
    return False
