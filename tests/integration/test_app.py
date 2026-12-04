from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI

from fast_chat_server import MatrixServer, Settings
from fast_chat_server.core.signing import SigningKey, VerifyKey, verify_signed_json

KEY = SigningKey.generate("test")


def make_settings(database_url: str, **overrides: object) -> Settings:
    return Settings(
        server_name="eng.corp.example",
        database_url=database_url,
        signing_key=KEY.to_line(),
        **overrides,  # type: ignore[arg-type]
    )


@pytest.fixture
async def host(database_url: str) -> AsyncIterator[tuple[httpx.AsyncClient, MatrixServer]]:
    if database_url.startswith("postgresql"):
        from tests.conftest import reset_postgres

        await reset_postgres(database_url)

    app = FastAPI()
    started: list[str] = []

    @app.get("/")
    async def root() -> dict[str, str]:
        return {"host": "ok"}

    @app.get("/{path:path}")
    async def catch_all(path: str) -> dict[str, str]:
        return {"caught": path}

    server = MatrixServer(make_settings(database_url))
    server.install(app, client_prefix="/chat")
    async with LifespanManager(app):
        started.append("yes")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://eng.corp.example") as c:
            yield c, server
    assert not server.started


async def test_host_routes_untouched(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    client, _ = host
    assert (await client.get("/")).json() == {"host": "ok"}
    assert (await client.get("/something/else")).json() == {"caught": "something/else"}


async def test_lifespan_started_server(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    _, server = host
    assert server.started
    assert server.bus.backend == "memory"


async def test_versions_under_prefix(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    client, _ = host
    resp = await client.get("/chat/_matrix/client/versions")
    assert resp.status_code == 200
    body = resp.json()
    assert "v1.12" in body["versions"]
    assert body["unstable_features"] == {}
    # The catch-all host route must not shadow Matrix paths, and the root has no client API.
    assert (await client.get("/_matrix/client/versions")).json() == {
        "caught": "_matrix/client/versions"
    }


async def test_well_known(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    client, _ = host
    resp = await client.get("/.well-known/matrix/client", headers={"Origin": "https://x.test"})
    assert resp.json() == {"m.homeserver": {"base_url": "https://eng.corp.example/chat"}}
    assert resp.headers["access-control-allow-origin"] == "*"
    resp = await client.get("/.well-known/matrix/server")
    assert resp.json() == {"m.server": "eng.corp.example:443"}


async def test_server_keys_are_self_signed(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    client, _ = host
    body = (await client.get("/_matrix/key/v2/server")).json()
    assert body["server_name"] == "eng.corp.example"
    ((key_id, entry),) = body["verify_keys"].items()
    assert key_id == "ed25519:test"
    verify_signed_json(body, "eng.corp.example", VerifyKey.from_base64(key_id, entry["key"]))


async def test_federation_version(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    client, _ = host
    body = (await client.get("/_matrix/federation/v1/version")).json()
    assert body["server"]["name"] == "fast-chat-server"


async def test_matrix_error_format(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    client, _ = host
    resp = await client.get("/chat/_matrix/client/v3/does-not-exist")
    assert resp.status_code == 404
    assert resp.json() == {"errcode": "M_UNRECOGNIZED", "error": "Unrecognized request"}
    resp = await client.post("/chat/_matrix/client/versions")
    assert resp.status_code == 405
    assert resp.json()["errcode"] == "M_UNRECOGNIZED"


async def test_cors_preflight(host: tuple[httpx.AsyncClient, MatrixServer]) -> None:
    client, _ = host
    resp = await client.options(
        "/chat/_matrix/client/versions",
        headers={
            "Origin": "https://ui.corp.example",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] in ("*", "https://ui.corp.example")


async def test_cors_allowlist() -> None:
    server = MatrixServer(
        make_settings(
            "sqlite+aiosqlite:///:memory:",
            cors={"allow_origins": ["https://ui.corp.example"]},
        )
    )
    app = server.asgi_app
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            ok = await client.get(
                "/_matrix/client/versions", headers={"Origin": "https://ui.corp.example"}
            )
            bad = await client.get(
                "/_matrix/client/versions", headers={"Origin": "https://evil.test"}
            )
    assert ok.headers["access-control-allow-origin"] == "https://ui.corp.example"
    assert "access-control-allow-origin" not in bad.headers


async def test_federation_disabled_hides_federation_paths() -> None:
    server = MatrixServer(
        make_settings("sqlite+aiosqlite:///:memory:", federation={"mode": "disabled"})
    )
    app = server.asgi_app
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            assert (await client.get("/_matrix/federation/v1/version")).status_code == 404
            assert (await client.get("/_matrix/key/v2/server")).status_code == 404
            assert (await client.get("/_matrix/client/versions")).status_code == 200


def test_cannot_serve_twice() -> None:
    server = MatrixServer(make_settings("sqlite+aiosqlite:///:memory:"))
    server.install(FastAPI())
    with pytest.raises(RuntimeError):
        _ = server.asgi_app
    with pytest.raises(RuntimeError):
        server.install(FastAPI())


@pytest.mark.parametrize("prefix", ["chat", "/chat/"])
def test_invalid_prefix(prefix: str) -> None:
    server = MatrixServer(make_settings("sqlite+aiosqlite:///:memory:"))
    with pytest.raises(ValueError):
        server.install(FastAPI(), client_prefix=prefix)


def test_not_started_errors() -> None:
    server = MatrixServer(make_settings("sqlite+aiosqlite:///:memory:"))
    with pytest.raises(RuntimeError):
        _ = server.db


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FCS_SERVER_NAME", "hr.corp.example:8448")
    monkeypatch.setenv("FCS_FEDERATION__MODE", "open")
    monkeypatch.setenv("FCS_FEDERATION__ALLOWLIST", '["eng.corp.example"]')
    monkeypatch.setenv("FCS_AUTH__GITLAB__ALLOWED_GROUPS", '["hr"]')
    monkeypatch.setenv("FCS_SIGNING_KEY_PATH", str(tmp_path / "k"))
    settings = Settings()  # type: ignore[call-arg]
    assert settings.federation.mode == "open"
    assert settings.federation.allowlist == ["eng.corp.example"]
    assert settings.auth.gitlab.allowed_groups == ["hr"]
    assert settings.federation_public_host == "hr.corp.example:8448"
    server = MatrixServer(settings)
    assert (tmp_path / "k").exists()
    assert (
        server.signing_key.to_line() == SigningKey.from_line((tmp_path / "k").read_text()).to_line()
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"server_name": "bad name"},
        {"server_name": "x.org", "default_room_version": "9"},
        {"server_name": "x.org", "federation": {"allowlist": ["not valid"]}},
    ],
)
def test_settings_validation(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Settings(**bad)  # type: ignore[arg-type]
