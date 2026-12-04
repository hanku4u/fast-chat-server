import pytest

from fast_chat_server.testing.harness import MatrixTestError, TestHomeserver


async def test_login_flows(hs: TestHomeserver) -> None:
    flows = await hs.anonymous().get("/v3/login")
    assert flows["flows"][0]["type"] == "m.login.sso"
    assert flows["flows"][0]["identity_providers"][0]["id"] == "gitlab"
    assert {"type": "m.login.token"} in flows["flows"]


async def test_sso_login_creates_user(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    assert alice.user_id == "@alice:eng.corp.example"
    me = await alice.get("/v3/account/whoami")
    assert me == {"user_id": alice.user_id, "device_id": alice.device_id, "is_guest": False}
    profile = await alice.get(f"/v3/profile/{alice.user_id}")
    assert profile["displayname"] == "Alice Anders"
    # Second login maps to the same account (GitLab sub), new device.
    again = await hs.login("alice")
    assert again.user_id == alice.user_id and again.device_id != alice.device_id


async def test_access_group_enforced(hs: TestHomeserver) -> None:
    with pytest.raises(MatrixTestError) as exc:
        await hs.login("carol")  # in "sales", not "eng"
    assert exc.value.status == 403


async def test_admin_group(hs: TestHomeserver) -> None:
    await hs.login("admin")
    async with hs.server.db.read() as session:
        from fast_chat_server.storage.models import User

        user = await session.get(User, "@admin:eng.corp.example")
        assert user is not None and user.is_admin


async def test_redirect_allowlist(hs: TestHomeserver) -> None:
    resp = await hs.anonymous().http.get(
        "/chat/_matrix/client/v3/login/sso/redirect",
        params={"redirectUrl": "https://evil.test/steal"},
    )
    assert resp.status_code == 400


async def test_login_token_single_use(hs: TestHomeserver) -> None:
    token = await hs.sso_login_token("bob")
    anon = hs.anonymous()
    await anon.post("/v3/login", {"type": "m.login.token", "token": token})
    with pytest.raises(MatrixTestError) as exc:
        await anon.post("/v3/login", {"type": "m.login.token", "token": token})
    assert exc.value.status == 403


async def test_bad_callback_state(hs: TestHomeserver) -> None:
    resp = await hs.anonymous().http.get(
        "/chat/_fcs/v1/sso/callback", params={"code": "x", "state": "nope"}
    )
    assert resp.status_code == 400


async def test_auth_errors(hs: TestHomeserver) -> None:
    anon = hs.anonymous()
    with pytest.raises(MatrixTestError) as exc:
        await anon.get("/v3/account/whoami")
    assert exc.value.errcode == "M_MISSING_TOKEN"
    anon.token = "fcs_nonsense"
    with pytest.raises(MatrixTestError) as exc:
        await anon.get("/v3/account/whoami")
    assert exc.value.errcode == "M_UNKNOWN_TOKEN"
    with pytest.raises(MatrixTestError) as exc:
        await hs.anonymous().post("/v3/login", {"type": "m.login.password", "password": "x"})
    assert exc.value.status == 400


async def test_refresh_and_logout(hs: TestHomeserver) -> None:
    bob = await hs.login("bob", refresh=True)
    login = bob.login_response  # type: ignore[attr-defined]
    assert login["expires_in_ms"] > 0
    refreshed = await hs.anonymous().post("/v3/refresh", {"refresh_token": login["refresh_token"]})
    old_token, bob.token = bob.token, refreshed["access_token"]
    await bob.get("/v3/account/whoami")
    # The previous access token stops working; the used refresh token can't be reused.
    stale = hs.anonymous()
    stale.token = old_token
    with pytest.raises(MatrixTestError):
        await stale.get("/v3/account/whoami")
    with pytest.raises(MatrixTestError):
        await hs.anonymous().post("/v3/refresh", {"refresh_token": login["refresh_token"]})
    # Reuse revoked the whole device session.
    with pytest.raises(MatrixTestError):
        await bob.get("/v3/account/whoami")


async def test_logout(hs: TestHomeserver) -> None:
    alice = await hs.login("alice")
    devices = await alice.get("/v3/devices")
    assert [d["device_id"] for d in devices["devices"]] == [alice.device_id]
    await alice.post("/v3/logout")
    with pytest.raises(MatrixTestError):
        await alice.get("/v3/account/whoami")


async def test_server_info(hs: TestHomeserver) -> None:
    info = await hs.anonymous().get("/chat/_fcs/v1/server")
    assert info["server_name"] == "eng.corp.example"
    assert info["sso"]["enabled"] is True
