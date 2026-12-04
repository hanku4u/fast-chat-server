"""A tiny OpenID Connect provider that behaves like GitLab, for tests and local dev.

Not for production: it signs in whoever is named in ``login_hint`` (or picked
from a list). Run it with ``fcs mock-oidc``.
"""

from __future__ import annotations

import base64
import hashlib
import html
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from joserfc import jwt
from joserfc.jwk import RSAKey


@dataclass
class MockUser:
    username: str
    name: str
    groups: list[str] = field(default_factory=list)
    sub: str = ""
    email: str = ""

    def __post_init__(self) -> None:
        self.sub = self.sub or str(abs(hash(self.username)) % 10_000_000)
        self.email = self.email or f"{self.username}@corp.example"


DEFAULT_USERS = [
    MockUser("alice", "Alice Anders", ["eng", "eng/platform"], sub="1001"),
    MockUser("bob", "Bob Brown", ["eng"], sub="1002"),
    MockUser("carol", "Carol Chen", ["sales"], sub="1003"),
    MockUser("admin", "Chat Admin", ["eng", "eng/chat-admins"], sub="1004"),
]


def create_mock_oidc_app(
    issuer: str,
    *,
    users: list[MockUser] | None = None,
    client_id: str = "fcs",
    client_secret: str = "secret",
    browser_url: str | None = None,
) -> FastAPI:
    """``browser_url`` is where browsers reach the provider, when it differs from the
    issuer URL the homeserver uses (e.g. ``localhost`` vs a Docker service name)."""
    issuer = issuer.rstrip("/")
    browser = (browser_url or issuer).rstrip("/")
    by_name = {u.username: u for u in (users or DEFAULT_USERS)}
    key = RSAKey.generate_key(2048, parameters={"kid": "mock-1", "alg": "RS256", "use": "sig"})
    codes: dict[str, dict[str, Any]] = {}
    access_tokens: dict[str, MockUser] = {}
    app = FastAPI(title="mock GitLab OIDC", docs_url=None, redoc_url=None)

    @app.get("/.well-known/openid-configuration")
    async def discovery() -> dict[str, Any]:
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{browser}/oauth/authorize",
            "token_endpoint": f"{issuer}/oauth/token",
            "userinfo_endpoint": f"{issuer}/oauth/userinfo",
            "jwks_uri": f"{issuer}/oauth/discovery/keys",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
        }

    @app.get("/oauth/discovery/keys")
    async def jwks() -> dict[str, Any]:
        return {"keys": [key.as_dict(private=False)]}

    @app.get("/oauth/authorize", response_model=None)
    async def authorize(request: Request) -> RedirectResponse | HTMLResponse:
        params = dict(request.query_params)
        if params.get("client_id") != client_id:
            raise HTTPException(400, "unknown client_id")
        username = params.get("login_hint")
        if username is None:
            links = "".join(
                f'<li><a href="?{html.escape(urlencode({**params, "login_hint": name}))}">'
                f"{html.escape(u.name)} ({html.escape(name)}: {', '.join(u.groups)})</a></li>"
                for name, u in by_name.items()
            )
            return HTMLResponse(f"<h1>Mock GitLab: sign in as</h1><ul>{links}</ul>")
        if username not in by_name:
            raise HTTPException(400, "unknown user")
        code = secrets.token_urlsafe(16)
        codes[code] = {
            "user": by_name[username],
            "nonce": params.get("nonce"),
            "redirect_uri": params["redirect_uri"],
            "challenge": params.get("code_challenge"),
        }
        query = urlencode({"code": code, "state": params.get("state", "")})
        return RedirectResponse(f"{params['redirect_uri']}?{query}", status_code=302)

    @app.post("/oauth/token")
    async def token(request: Request) -> dict[str, Any]:
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
        code = form.get("code", "")
        redirect_uri = form.get("redirect_uri", "")
        code_verifier = form.get("code_verifier", "")
        if (form.get("client_id"), form.get("client_secret")) != (client_id, client_secret):
            raise HTTPException(401, "invalid client")
        grant = codes.pop(code, None)
        if grant is None or grant["redirect_uri"] != redirect_uri:
            raise HTTPException(400, "invalid code")
        if grant["challenge"]:
            digest = hashlib.sha256(code_verifier.encode()).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != grant["challenge"]:
                raise HTTPException(400, "PKCE verification failed")
        user: MockUser = grant["user"]
        now = int(time.time())
        claims = {
            "iss": issuer,
            "aud": client_id,
            "sub": user.sub,
            "iat": now,
            "exp": now + 300,
            "nonce": grant["nonce"],
            "name": user.name,
            "nickname": user.username,
            "preferred_username": user.username,
            "email": user.email,
            "groups_direct": user.groups,
        }
        id_token = jwt.encode({"alg": "RS256", "kid": "mock-1"}, claims, key)
        access = secrets.token_urlsafe(16)
        access_tokens[access] = user
        return {
            "access_token": access,
            "token_type": "Bearer",
            "id_token": id_token,
            "expires_in": 300,
        }

    @app.get("/oauth/userinfo")
    async def userinfo(request: Request) -> dict[str, Any]:
        auth = request.headers.get("authorization", "")
        user = access_tokens.get(auth.removeprefix("Bearer "))
        if user is None:
            raise HTTPException(401, "invalid token")
        return {
            "sub": user.sub,
            "nickname": user.username,
            "name": user.name,
            "groups": user.groups,
        }

    return app
