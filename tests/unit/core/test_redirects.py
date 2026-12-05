"""SSO redirect allowlist matching (#11)."""

from __future__ import annotations

import pytest

from fast_chat_server.core.redirects import check_redirect_pattern, redirect_url_allowed
from fast_chat_server.settings import Settings

PATTERNS = ["https://ui.example/*", "http://localhost:5173/*", "https://exact.example/cb"]


@pytest.mark.parametrize(
    "url",
    [
        "https://ui.example/",
        "https://ui.example/login/callback?x=1#frag",
        "https://UI.Example/app",  # host names are case-insensitive
        "http://localhost:5173/",
        "https://exact.example/cb",
    ],
)
def test_allowed(url: str) -> None:
    assert redirect_url_allowed(url, PATTERNS)


@pytest.mark.parametrize(
    "url",
    [
        "https://ui.example.evil.test/",  # the old fnmatch hole
        "https://ui.example",  # no path: the pattern wants /...
        "http://ui.example/",  # scheme differs
        "https://ui.example:8443/",  # port differs
        "http://localhost:5174/",
        "https://ui.example@evil.test/",  # credentials in the URL
        "https://evil.test@ui.example/",
        "https://ui.example\\@evil.test/",  # browsers treat \\ as /
        "https://ui.example/\\evil.test",
        "https://ui.example/ x",
        "https://exact.example/cb/more",
        "https://exact.example/cbx",
        "javascript:alert(1)//https://ui.example/",
        "",
        "/relative/path",
    ],
)
def test_refused(url: str) -> None:
    assert not redirect_url_allowed(url, PATTERNS)


@pytest.mark.parametrize(
    "pattern",
    ["https://ui.example*", "https://*.example/*", "https*://ui.example/*", "ui.example/*", "*"],
)
def test_wildcards_outside_the_path_are_rejected(pattern: str) -> None:
    with pytest.raises(ValueError, match="redirect"):
        check_redirect_pattern(pattern)
    with pytest.raises(ValueError):
        Settings(server_name="eng.example", auth={"sso_redirect_allowlist": [pattern]})


def test_valid_patterns() -> None:
    for pattern in PATTERNS:
        check_redirect_pattern(pattern)
