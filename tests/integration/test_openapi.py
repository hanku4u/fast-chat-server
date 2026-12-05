"""The OpenAPI docs (enable_docs) describe the access token, so Swagger UI offers
an Authorize button and sends the token with "Try it out"."""

from __future__ import annotations

from pathlib import Path

from fast_chat_server.testing.harness import PREFIX, TestHomeserver


async def test_openapi_declares_the_access_token(tmp_path: Path) -> None:
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/d.db", enable_docs=True
    ) as hs:
        alice = await hs.login("alice")
        resp = await alice.http.get(f"{PREFIX}/_matrix/client/openapi.json")
        assert resp.status_code == 200
        spec = resp.json()

        schemes = spec["components"]["securitySchemes"]
        assert schemes == {
            "accessToken": {
                "type": "http",
                "scheme": "bearer",
                "description": schemes["accessToken"]["description"],
            }
        }
        paths = spec["paths"]
        # Endpoints that need a token say so; public ones don't.
        assert paths["/v3/joined_rooms"]["get"]["security"] == [{"accessToken": []}]
        assert "security" not in paths["/versions"]["get"]

        # The admin API documents it too.
        admin = (await alice.http.get(f"{PREFIX}/_fcs/admin/v1/openapi.json")).json()
        assert "accessToken" in admin["components"]["securitySchemes"]


async def test_auth_errors_are_unchanged(hs: TestHomeserver) -> None:
    """Declaring the scheme doesn't change behaviour: no token is still Matrix's 401,
    and the deprecated access_token query parameter still works."""
    alice = await hs.login("alice")
    missing = await alice.http.get(f"{PREFIX}/_matrix/client/v3/joined_rooms")
    assert missing.status_code == 401
    assert missing.json()["errcode"] == "M_MISSING_TOKEN"
    bad = await alice.http.get(
        f"{PREFIX}/_matrix/client/v3/joined_rooms", headers={"Authorization": "Basic abc"}
    )
    assert bad.status_code == 401 and bad.json()["errcode"] == "M_MISSING_TOKEN"
    query = await alice.http.get(
        f"{PREFIX}/_matrix/client/v3/joined_rooms", params={"access_token": alice.token}
    )
    assert query.status_code == 200
