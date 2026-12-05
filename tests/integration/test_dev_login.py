"""auth.dev_login: temporary users with random names, for local development."""

from __future__ import annotations

import re
from pathlib import Path

from fast_chat_server.testing.harness import PREFIX, TestHomeserver

REGISTER = f"{PREFIX}/_matrix/client/v3/register"
DUMMY = {"auth": {"type": "m.login.dummy"}}


def dev_server(tmp_path: Path, **auth: object) -> TestHomeserver:
    return TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/d.db",
        auth={"dev_login": True, **auth},
    )


async def test_off_by_default(hs: TestHomeserver) -> None:
    assert hs.http is not None
    resp = await hs.http.post(REGISTER, json=DUMMY)
    assert resp.status_code == 403
    assert resp.json()["errcode"] == "M_FORBIDDEN"
    info = (await hs.http.get(f"{PREFIX}/_fcs/v1/server")).json()
    assert info["dev_login"] is False


async def test_registers_a_temporary_user(tmp_path: Path) -> None:
    async with dev_server(tmp_path) as hs:
        assert hs.http is not None
        info = (await hs.http.get(f"{PREFIX}/_fcs/v1/server")).json()
        assert info["dev_login"] is True

        # Step one of user-interactive auth: the server lists the dummy stage.
        first = await hs.http.post(REGISTER, json={})
        assert first.status_code == 401
        assert first.json()["flows"] == [{"stages": ["m.login.dummy"]}]
        assert first.json()["session"]

        resp = await hs.http.post(
            REGISTER,
            json={**DUMMY, "username": "admin", "password": "ignored", "refresh_token": True},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # The requested name is ignored: the server picks a random one.
        assert re.fullmatch(
            rf"@dev-[a-z]+-[a-z]+-\d{{4}}:{re.escape(hs.server_name)}", body["user_id"]
        )
        assert body["access_token"] and body["device_id"] and body["refresh_token"]

        headers = {"Authorization": f"Bearer {body['access_token']}"}
        who = await hs.http.get(f"{PREFIX}/_matrix/client/v3/account/whoami", headers=headers)
        assert who.json()["user_id"] == body["user_id"]
        profile = await hs.http.get(f"{PREFIX}/_matrix/client/v3/profile/{body['user_id']}")
        assert re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", profile.json()["displayname"])

        # A temporary user can do what other users do, but isn't an admin.
        room = await hs.http.post(
            f"{PREFIX}/_matrix/client/v3/createRoom", json={"name": "scratch"}, headers=headers
        )
        assert room.status_code == 200
        admin = await hs.http.get(f"{PREFIX}/_fcs/admin/v1/server", headers=headers)
        assert admin.status_code == 403

        # Each registration is a new user.
        again = (await hs.http.post(REGISTER, json=DUMMY)).json()
        assert again["user_id"] != body["user_id"]


async def test_inhibit_login_and_guests(tmp_path: Path) -> None:
    async with dev_server(tmp_path) as hs:
        assert hs.http is not None
        quiet = (await hs.http.post(REGISTER, json={**DUMMY, "inhibit_login": True})).json()
        assert quiet["user_id"].startswith("@dev-")
        assert "access_token" not in quiet

        guest = await hs.http.post(REGISTER, params={"kind": "guest"}, json=DUMMY)
        assert guest.status_code == 403
        assert guest.json()["errcode"] == "M_GUEST_ACCESS_FORBIDDEN"

        bad = await hs.http.post(REGISTER, json={**DUMMY, "device_id": 7})
        assert bad.status_code == 400


async def test_works_without_gitlab(tmp_path: Path) -> None:
    """With dev_login, a server with no SSO configured is still usable."""
    async with dev_server(tmp_path, gitlab={"issuer": None, "client_id": None}) as hs:
        assert hs.http is not None
        flows = (await hs.http.get(f"{PREFIX}/_matrix/client/v3/login")).json()["flows"]
        assert all(flow["type"] != "m.login.sso" for flow in flows)
        resp = await hs.http.post(REGISTER, json=DUMMY)
        assert resp.status_code == 200
