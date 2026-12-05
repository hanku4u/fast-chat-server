"""GitLab SSO via OpenID Connect (decisions D3, D6, D7).

Flow: client → ``/login/sso/redirect?redirectUrl=…`` → GitLab authorize (code +
PKCE) → ``/_fcs/v1/sso/callback`` → user provisioned → redirect to
``redirectUrl?loginToken=…`` → client ``POST /login`` with ``m.login.token``.

Works with any OIDC provider that publishes discovery metadata; GitLab-specific
parts are the claim names (``nickname``, ``groups_direct``).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from fast_chat_server.core.redirects import redirect_url_allowed
from fast_chat_server.errors import ErrCode, MatrixError

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

PROVIDER_ID = "gitlab"
STATE_TTL_MS = 10 * 60 * 1000
METADATA_TTL_S = 3600


def group_matches(group: str, configured: list[str]) -> bool:
    """A configured access group also covers its subgroups ("eng" matches "eng/platform")."""
    return any(group == c or group.startswith(c.rstrip("/") + "/") for c in configured)


def append_query(url: str, **params: str) -> str:
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True) + list(params.items())
    return urlunsplit(parts._replace(query=urlencode(query)))


class SsoService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self.config = server.settings.auth.gitlab
        self._metadata: dict[str, Any] | None = None
        self._metadata_fetched = 0.0
        self._jwks: KeySet | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.config.issuer and self.config.client_id)

    @property
    def callback_url(self) -> str:
        return f"{self.server.client_base_url}/_fcs/v1/sso/callback"

    def _client_secret(self) -> str:
        if self.config.client_secret is not None:
            return self.config.client_secret.get_secret_value()
        if self.config.client_secret_file is not None:
            return self.config.client_secret_file.read_text().strip()
        return ""

    def check_redirect_url(self, url: str) -> None:
        if not redirect_url_allowed(url, self.server.settings.auth.sso_redirect_allowlist):
            raise MatrixError(
                400, ErrCode.FORBIDDEN, "redirectUrl is not in the SSO redirect allowlist"
            )

    # --- OIDC plumbing -------------------------------------------------------------

    @property
    def http(self) -> httpx.AsyncClient:
        return self.server.http

    async def metadata(self) -> dict[str, Any]:
        if self._metadata is None or time.monotonic() - self._metadata_fetched > METADATA_TTL_S:
            issuer = str(self.config.issuer).rstrip("/")
            resp = await self.http.get(f"{issuer}/.well-known/openid-configuration")
            resp.raise_for_status()
            self._metadata = resp.json()
            self._metadata_fetched = time.monotonic()
        return self._metadata

    async def _keys(self, *, refresh: bool = False) -> KeySet:
        if self._jwks is None or refresh:
            meta = await self.metadata()
            resp = await self.http.get(meta["jwks_uri"])
            resp.raise_for_status()
            self._jwks = KeySet.import_key_set(resp.json())
        return self._jwks

    async def _decode_id_token(self, id_token: str, nonce: str) -> dict[str, Any]:
        try:
            try:
                token = jwt.decode(id_token, await self._keys(), algorithms=["RS256", "ES256"])
            except JoseError:
                # Key rotation: refetch the JWKS once.
                token = jwt.decode(
                    id_token, await self._keys(refresh=True), algorithms=["RS256", "ES256"]
                )
            meta = await self.metadata()
            jwt.JWTClaimsRegistry(
                iss={"essential": True, "value": str(meta.get("issuer", self.config.issuer))},
                aud={"essential": True, "value": str(self.config.client_id)},
                exp={"essential": True},
                nonce={"essential": True, "value": nonce},
                sub={"essential": True},
            ).validate(token.claims)
        except JoseError as exc:
            raise MatrixError(403, ErrCode.FORBIDDEN, f"Invalid ID token: {exc}") from None
        return dict(token.claims)

    # --- flow -----------------------------------------------------------------------

    async def start(self, redirect_url: str) -> str:
        if not self.enabled:
            raise MatrixError(400, ErrCode.UNRECOGNIZED, "SSO is not configured")
        self.check_redirect_url(redirect_url)
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        await self.server.bus.cache.set(
            f"sso_state:{state}",
            json.dumps(
                {"redirect_url": redirect_url, "nonce": nonce, "verifier": verifier}
            ).encode(),
            ttl_ms=STATE_TTL_MS,
        )
        meta = await self.metadata()
        scopes = ["openid", "profile", "email"]
        return append_query(
            meta["authorization_endpoint"],
            response_type="code",
            client_id=str(self.config.client_id),
            redirect_uri=self.callback_url,
            scope=" ".join(scopes),
            state=state,
            nonce=nonce,
            code_challenge=challenge,
            code_challenge_method="S256",
        )

    async def finish(self, code: str, state: str) -> str:
        """Complete the flow. Returns the URL to redirect the browser to."""
        key = f"sso_state:{state}"
        raw = await self.server.bus.cache.pop(key)
        if raw is None:
            raise MatrixError(400, ErrCode.FORBIDDEN, "Unknown or expired SSO session")
        pending = json.loads(raw)

        meta = await self.metadata()
        resp = await self.http.post(
            meta["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.callback_url,
                "client_id": str(self.config.client_id),
                "client_secret": self._client_secret(),
                "code_verifier": pending["verifier"],
            },
            headers={"Accept": "application/json"},
        )
        if resp.status_code != 200:
            raise MatrixError(403, ErrCode.FORBIDDEN, "GitLab rejected the authorization code")
        try:
            tokens = resp.json()
        except ValueError:
            tokens = None
        id_token = tokens.get("id_token") if isinstance(tokens, dict) else None
        if not isinstance(id_token, str):
            raise MatrixError(502, ErrCode.UNKNOWN, "GitLab's token response has no id_token")
        claims = await self._decode_id_token(id_token, pending["nonce"])

        groups = [str(g) for g in claims.get("groups_direct", []) or []]
        if self.config.include_inherited_groups and "userinfo_endpoint" in meta:
            info = await self.http.get(
                meta["userinfo_endpoint"],
                headers={"Authorization": f"Bearer {tokens['access_token']}"},
            )
            if info.status_code == 200:
                groups += [str(g) for g in info.json().get("groups", []) or []]

        allowed = self.config.allowed_groups
        if allowed and not any(group_matches(g, allowed) for g in groups):
            raise MatrixError(
                403, ErrCode.FORBIDDEN, "You are not in a GitLab group with access to this server"
            )
        is_admin = any(group_matches(g, self.config.admin_groups) for g in groups)
        username = str(claims.get("nickname") or claims.get("preferred_username") or claims["sub"])
        user_id = await self.server.auth.provision_user(
            provider=PROVIDER_ID,
            subject=str(claims["sub"]),
            username=username,
            display_name=claims.get("name"),
            is_admin=is_admin,
        )
        login_token = await self.server.auth.create_login_token(user_id)
        return append_query(pending["redirect_url"], loginToken=login_token)
