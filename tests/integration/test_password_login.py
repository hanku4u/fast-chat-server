"""auth.password_login: user names and passwords, open or admin-only registration,
password changes, the admin API and the ``fcs user`` commands."""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from fast_chat_server.testing.harness import (
    PREFIX,
    MatrixTestClient,
    MatrixTestError,
    TestHomeserver,
)
from tests.conftest import REDIS_URL, reset_postgres

ADMIN = f"{PREFIX}/_fcs/admin/v1"
INFO = f"{PREFIX}/_fcs/v1/server"
DUMMY = {"type": "m.login.dummy"}

Factory = Callable[..., AbstractAsyncContextManager[TestHomeserver]]


@pytest.fixture
def homeserver(database_url: str) -> Factory:
    """A server with password login on; keyword arguments go to ``auth``."""

    @asynccontextmanager
    async def make(**auth: Any) -> AsyncIterator[TestHomeserver]:
        if database_url.startswith("postgresql"):
            await reset_postgres(database_url)
        if REDIS_URL:
            from redis.asyncio import Redis

            client = Redis.from_url(REDIS_URL)
            await client.flushdb()
            await client.aclose()
        async with TestHomeserver(
            database_url=database_url,
            redis_url=REDIS_URL,
            auth={"password_login": True, **auth},
        ) as hs:
            yield hs

    return make


async def password_login(
    hs: TestHomeserver, user: str, password: str, *, expect: int = 200, **extra: Any
) -> Any:
    body = {
        "type": "m.login.password",
        "identifier": {"type": "m.id.user", "user": user},
        "password": password,
        **extra,
    }
    return await hs.anonymous().post("/v3/login", body, expect=expect)


def as_client(hs: TestHomeserver, result: dict[str, Any]) -> MatrixTestClient:
    assert hs.http is not None
    return MatrixTestClient(hs.http, result["access_token"], result["user_id"], result["device_id"])


async def test_off_by_default(hs: TestHomeserver) -> None:
    anon = hs.anonymous()
    flows = [f["type"] for f in (await anon.get("/v3/login"))["flows"]]
    assert "m.login.password" not in flows
    with pytest.raises(MatrixTestError) as err:
        await password_login(hs, "alice", "whatever1")
    assert err.value.status == 400
    info = await anon.get(INFO)
    assert info["password_login"] is False
    assert info["registration"] == "admin"
    admin = await hs.login("admin")
    await admin.post(f"{ADMIN}/users", {"username": "carol", "password": "longenough"}, expect=400)


async def test_admin_created_users_sign_in(homeserver: Factory) -> None:
    async with homeserver() as hs:
        anon = hs.anonymous()
        flows = [f["type"] for f in (await anon.get("/v3/login"))["flows"]]
        assert flows[0] == "m.login.password"
        info = await anon.get(INFO)
        assert info["password_login"] is True
        assert info["registration"] == "admin"
        # Registration stays closed.
        err = await anon.post(
            "/v3/register", {"username": "x", "password": "longenough", "auth": DUMMY}, expect=403
        )
        assert err["errcode"] == "M_FORBIDDEN"

        admin = await hs.login("admin")
        user = await admin.post(
            f"{ADMIN}/users",
            {"username": "Carol", "password": "correct horse", "display_name": "Carol C"},
        )
        assert user["user_id"] == f"@carol:{hs.server_name}"
        assert user["admin"] is False
        detail = await admin.get(f"{ADMIN}/users/@carol:{hs.server_name}")
        assert detail["has_password"] is True
        taken = await admin.post(
            f"{ADMIN}/users", {"username": "carol", "password": "longenough"}, expect=400
        )
        assert taken["errcode"] == "M_USER_IN_USE"
        weak = await admin.post(
            f"{ADMIN}/users", {"username": "d", "password": "short"}, expect=400
        )
        assert weak["errcode"] == "M_WEAK_PASSWORD"

        # The user name, any case, or the full user ID; the older "user" field too.
        for name in ("carol", "CAROL", f"@carol:{hs.server_name}"):
            result = await password_login(hs, name, "correct horse", refresh_token=True)
            assert result["user_id"] == f"@carol:{hs.server_name}"
            assert result["refresh_token"]
        legacy = await anon.post(
            "/v3/login", {"type": "m.login.password", "user": "carol", "password": "correct horse"}
        )
        carol = as_client(hs, legacy)
        account = await carol.get(f"{PREFIX}/_fcs/v1/account")
        assert account["has_password"] is True
        assert account["identity_providers"] == []
        gitlab_user = await hs.login("bob")
        account = await gitlab_user.get(f"{PREFIX}/_fcs/v1/account")
        assert account["has_password"] is False
        assert account["identity_providers"] == ["gitlab"]
        assert (await carol.get("/v3/account/whoami"))["user_id"] == carol.user_id
        profile = await carol.get(f"/v3/profile/{carol.user_id}")
        assert profile["displayname"] == "Carol C"

        # Wrong password and unknown user look the same.
        wrong = await password_login(hs, "carol", "wrong horse", expect=403)
        unknown = await password_login(hs, "nobody", "wrong horse", expect=403)
        assert wrong == unknown
        # A GitLab user has no password.
        await hs.login("alice")
        await password_login(hs, "alice", "anything", expect=403)
        await password_login(hs, "@carol:elsewhere.example", "correct horse", expect=400)

        # Deactivated users can't sign in.
        await admin.post(f"{ADMIN}/users/{carol.user_id}/deactivate", {"leave_rooms": False})
        gone = await password_login(hs, "carol", "correct horse", expect=403)
        assert gone["errcode"] == "M_USER_DEACTIVATED"

        # Non-admins can't create users.
        alice = await hs.login("alice")
        await alice.post(f"{ADMIN}/users", {"username": "e", "password": "longenough"}, expect=403)


async def test_failed_attempts_lock_the_user_name(homeserver: Factory) -> None:
    async with homeserver(login_attempts_per_window=3) as hs:
        admin = await hs.login("admin")
        await admin.post(f"{ADMIN}/users", {"username": "dave", "password": "right password"})
        for _ in range(3):
            await password_login(hs, "dave", "wrong password", expect=403)
        locked = await password_login(hs, "dave", "right password", expect=429)
        assert locked["errcode"] == "M_LIMIT_EXCEEDED"
        assert locked["retry_after_ms"] > 0
        # Other users are unaffected.
        await admin.post(f"{ADMIN}/users", {"username": "erin", "password": "right password"})
        await password_login(hs, "erin", "right password")


async def test_open_registration(homeserver: Factory) -> None:
    async with homeserver(registration="open", password_min_length=10) as hs:
        anon = hs.anonymous()
        info = await anon.get(INFO)
        assert info["registration"] == "open"
        assert info["password_min_length"] == 10

        first = await anon.post(
            "/v3/register", {"username": "frank", "password": "long enough!"}, expect=401
        )
        assert first["flows"] == [{"stages": ["m.login.dummy"]}]
        assert (await anon.get("/v3/register/available", params={"username": "frank"}))["available"]
        result = await anon.post(
            "/v3/register",
            {"username": "frank", "password": "long enough!", "auth": DUMMY, "refresh_token": True},
        )
        assert result["user_id"] == f"@frank:{hs.server_name}"
        assert result["access_token"] and result["refresh_token"]
        frank = as_client(hs, result)
        await frank.create_room(name="Frank's room")

        taken = await anon.get("/v3/register/available", params={"username": "Frank"}, expect=400)
        assert taken["errcode"] == "M_USER_IN_USE"
        again = await anon.post(
            "/v3/register",
            {"username": "frank", "password": "long enough!", "auth": DUMMY},
            expect=400,
        )
        assert again["errcode"] == "M_USER_IN_USE"
        bad = await anon.post(
            "/v3/register",
            {"username": "no spaces", "password": "long enough!", "auth": DUMMY},
            expect=400,
        )
        assert bad["errcode"] == "M_INVALID_USERNAME"
        weak = await anon.post(
            "/v3/register", {"username": "gina", "password": "too short", "auth": DUMMY}, expect=400
        )
        assert weak["errcode"] == "M_WEAK_PASSWORD"
        missing = await anon.post("/v3/register", {"auth": DUMMY}, expect=400)
        assert missing["errcode"] == "M_MISSING_PARAM"
        await password_login(hs, "frank", "long enough!")

        quiet = await anon.post(
            "/v3/register",
            {"username": "hank", "password": "long enough!", "auth": DUMMY, "inhibit_login": True},
        )
        assert "access_token" not in quiet


async def test_open_registration_with_dev_login(homeserver: Factory) -> None:
    """Both on: a user name makes a real account, none a temporary one."""
    async with homeserver(registration="open", dev_login=True) as hs:
        anon = hs.anonymous()
        temp = await anon.post("/v3/register", {"auth": DUMMY})
        assert temp["user_id"].startswith("@dev-")
        real = await anon.post(
            "/v3/register", {"username": "ivy", "password": "long enough", "auth": DUMMY}
        )
        assert real["user_id"] == f"@ivy:{hs.server_name}"


async def test_change_password(homeserver: Factory) -> None:
    async with homeserver() as hs:
        admin = await hs.login("admin")
        await admin.post(f"{ADMIN}/users", {"username": "jo", "password": "first password"})
        laptop = as_client(hs, await password_login(hs, "jo", "first password"))
        phone = as_client(hs, await password_login(hs, "jo", "first password"))

        step = await laptop.post(
            "/v3/account/password", {"new_password": "second password"}, expect=401
        )
        assert step["flows"] == [{"stages": ["m.login.password"]}]
        await laptop.post(
            "/v3/account/password",
            {
                "new_password": "second password",
                "auth": {"type": "m.login.password", "password": "not my password"},
            },
            expect=403,
        )
        await laptop.post(
            "/v3/account/password",
            {
                "new_password": "second password",
                "auth": {
                    "type": "m.login.password",
                    "identifier": {"type": "m.id.user", "user": "admin"},
                    "password": "first password",
                },
            },
            expect=403,
        )
        await laptop.post(
            "/v3/account/password",
            {
                "new_password": "second password",
                "auth": {
                    "type": "m.login.password",
                    "identifier": {"type": "m.id.user", "user": "jo"},
                    "password": "first password",
                },
            },
        )
        # This device stays signed in; the others are signed out.
        await laptop.get("/v3/account/whoami")
        gone = await phone.get("/v3/account/whoami", expect=401)
        assert gone["errcode"] == "M_UNKNOWN_TOKEN"
        await password_login(hs, "jo", "first password", expect=403)
        await password_login(hs, "jo", "second password")


async def test_admin_resets_passwords_and_admin_rights(homeserver: Factory) -> None:
    async with homeserver() as hs:
        admin = await hs.login("admin")
        await admin.post(f"{ADMIN}/users", {"username": "kim", "password": "first password"})
        kim = as_client(hs, await password_login(hs, "kim", "first password"))
        await kim.get(f"{ADMIN}/server", expect=403)

        await admin.post(f"{ADMIN}/users/{kim.user_id}/password", {"password": "reset password"})
        await kim.get("/v3/account/whoami", expect=401)
        kim = as_client(hs, await password_login(hs, "kim", "reset password"))

        await admin.post(f"{ADMIN}/users/{kim.user_id}/admin", {"admin": True})
        await kim.get(f"{ADMIN}/server")
        own = await kim.post(f"{ADMIN}/users/{kim.user_id}/admin", {"admin": False}, expect=400)
        assert "own" in own["error"]
        await admin.post(f"{ADMIN}/users/{kim.user_id}/admin", {"admin": False})
        await kim.get(f"{ADMIN}/server", expect=403)

        audit = await admin.get(f"{ADMIN}/audit", params={"target": kim.user_id})
        assert {e["action"] for e in audit["entries"]} >= {
            "create_user",
            "set_password",
            "set_admin",
        }


def test_cli_user_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Synchronous: the commands run their own event loop, like from a shell."""
    from fast_chat_server.cli import main

    db_url = f"sqlite+aiosqlite:///{tmp_path}/cli.db"
    monkeypatch.setenv("FCS_SERVER_NAME", "cli.example")
    monkeypatch.setenv("FCS_DATABASE_URL", db_url)
    monkeypatch.setenv("FCS_AUTH__PASSWORD_LOGIN", "true")

    def run(*args: str, stdin: str = "") -> int:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        return main(list(args))

    def server_check(check: Callable[[TestHomeserver], Any]) -> None:
        async def go() -> None:
            async with TestHomeserver(
                server_name="cli.example", database_url=db_url, auth={"password_login": True}
            ) as hs:
                await check(hs)

        asyncio.run(go())

    assert (
        run("user", "add", "Root", "--admin", "--password-stdin", stdin="an admin password\n") == 0
    )
    assert "created @root:cli.example (server admin)" in capsys.readouterr().out
    assert run("user", "add", "root", "--password-stdin", stdin="an admin password\n") == 1
    with pytest.raises(SystemExit):
        run("user", "add", "other", "--password-stdin", stdin="short\n")

    async def root_is_admin(hs: TestHomeserver) -> None:
        root = as_client(hs, await password_login(hs, "root", "an admin password"))
        await root.get(f"{ADMIN}/server")

    server_check(root_is_admin)

    assert run("user", "passwd", "root", "--password-stdin", stdin="a new password\n") == 0
    assert run("user", "no-admin", "root") == 0
    assert "no longer a server admin" in capsys.readouterr().out
    assert run("user", "admin", "nobody") == 1

    async def new_password(hs: TestHomeserver) -> None:
        await password_login(hs, "root", "an admin password", expect=403)
        root = as_client(hs, await password_login(hs, "root", "a new password"))
        await root.get(f"{ADMIN}/server", expect=403)

    server_check(new_password)


async def test_standalone_app_serves_the_bundled_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asgi_lifespan import LifespanManager

    from fast_chat_server import MatrixServer, Settings, web

    web_dir = tmp_path / "web"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<!doctype html><title>chat</title>")
    monkeypatch.setattr(web, "WEB_DIR", web_dir)

    def settings(**extra: Any) -> Settings:
        return Settings(
            server_name="solo.example",
            database_url=f"sqlite+aiosqlite:///{tmp_path}/solo.db",
            **extra,
        )

    app = MatrixServer(settings(web_client_brand="Team chat")).asgi_app
    async with (
        LifespanManager(app) as manager,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.app), base_url="http://127.0.0.1:8008"
        ) as http,
    ):
        assert "<title>chat</title>" in (await http.get("/")).text
        config = (await http.get("/config.json")).json()
        assert config == {
            "homeserver_url": "http://127.0.0.1:8008",
            "server_name": "solo.example",
            "brand": "Team chat",
        }
        # The Matrix API still wins over the client's files.
        assert (await http.get("/_matrix/client/versions")).status_code == 200

    app = MatrixServer(settings(web_client=False)).asgi_app
    async with (
        LifespanManager(app) as manager,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.app), base_url="http://127.0.0.1:8008"
        ) as http,
    ):
        assert (await http.get("/")).status_code == 404
