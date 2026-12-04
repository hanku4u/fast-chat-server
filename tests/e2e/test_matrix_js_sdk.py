"""Runs tests/e2e/js/e2e.mjs (matrix-js-sdk) against real server processes.

Skipped unless Node.js is installed and ``npm ci`` has been run in tests/e2e/js.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

JS_DIR = Path(__file__).parent / "js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not (JS_DIR / "node_modules" / "matrix-js-sdk").exists(),
    reason="needs node and `npm ci` in tests/e2e/js",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait(url: str, proc: subprocess.Popen[bytes]) -> None:
    for _ in range(100):
        if proc.poll() is not None:
            raise RuntimeError(f"process exited early for {url}")
        try:
            if httpx.get(url).status_code < 500:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"{url} did not come up")


@pytest.fixture
def servers(tmp_path: Path) -> Iterator[str]:
    oidc_port, fcs_port = _free_port(), _free_port()
    issuer = f"http://127.0.0.1:{oidc_port}"
    base_url = f"http://127.0.0.1:{fcs_port}"
    env = {
        **os.environ,
        "FCS_SERVER_NAME": "eng.corp.example",
        "FCS_PUBLIC_BASEURL": base_url,
        "FCS_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'fcs.db'}",
        "FCS_SIGNING_KEY_PATH": str(tmp_path / "signing.key"),
        "FCS_MEDIA__STORE_PATH": str(tmp_path / "media"),
        "FCS_AUTH__GITLAB__ISSUER": issuer,
        "FCS_AUTH__GITLAB__CLIENT_ID": "fcs",
        "FCS_AUTH__GITLAB__CLIENT_SECRET": "secret",
        "FCS_AUTH__GITLAB__ALLOWED_GROUPS": '["eng"]',
        "FCS_AUTH__SSO_REDIRECT_ALLOWLIST": '["http://ui.test/*"]',
    }
    if os.environ.get("FCS_TEST_DATABASE_URL"):
        env["FCS_DATABASE_URL"] = os.environ["FCS_TEST_DATABASE_URL"]
    if os.environ.get("FCS_TEST_REDIS_URL"):
        env["FCS_REDIS_URL"] = os.environ["FCS_TEST_REDIS_URL"]
    cli = [sys.executable, "-m", "fast_chat_server.cli"]
    procs = [
        subprocess.Popen(
            [*cli, "mock-oidc", "--port", str(oidc_port)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ),
        subprocess.Popen(
            [*cli, "run", "--port", str(fcs_port)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        ),
    ]
    try:
        _wait(f"{issuer}/.well-known/openid-configuration", procs[0])
        _wait(f"{base_url}/_matrix/client/versions", procs[1])
        yield base_url
    finally:
        for proc in procs:
            proc.terminate()
            proc.wait(timeout=20)


def test_matrix_js_sdk(servers: str) -> None:
    if os.environ.get("FCS_TEST_DATABASE_URL"):
        pytest.skip("e2e runs against SQLite only (Postgres DB is shared with other tests)")
    result = subprocess.run(
        ["node", "e2e.mjs"],
        cwd=JS_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "FCS_BASE_URL": servers, "FCS_UI_CALLBACK": "http://ui.test/callback"},
    )
    print(result.stdout)
    print(result.stderr, file=sys.stderr)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "e2e: OK" in result.stdout
