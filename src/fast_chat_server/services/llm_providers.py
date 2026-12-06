"""People's own LLM providers, for agents that run on them (``agents.credentials = "user"``).

A person picks OpenAI or an OpenAI-compatible server, a model and an API key in
their settings. Agents then run on that when this person asks them, so their
tokens go on the person's bill instead of the operator's.

* Keys are encrypted at rest with ``agents.credentials_key`` (XChaCha20-Poly1305,
  bound to the user ID), and never returned by any API once saved: only their
  last four characters are.
* Base URLs are where the server sends a person's prompts (and key), so they are
  restricted: OpenAI, the OpenAI-compatible servers an admin listed in
  ``agents.allowed_base_urls`` (which may be on private networks), and, with
  ``agents.allow_public_base_urls``, other https URLs whose host resolves to
  public addresses only. That last check is made on every request, redirects
  included.
* A key is only sent to the base URL it was saved with: changing the provider or
  the base URL needs the key again.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import logging
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import httpx
from nacl import bindings
from nacl.exceptions import CryptoError
from sqlalchemy import delete, func, select

from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import AgentRun, UserLlmProvider

# The OpenAI SDK's HTTP library: httpx2 in current releases, httpx before. Clients
# handed to it must be of the same family.
_http: Any
try:
    import httpx2 as _http
except ImportError:  # pragma: no cover - older openai releases
    _http = httpx

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

ProviderName = Literal["openai", "openai_compatible"]
PROVIDERS: tuple[ProviderName, ...] = ("openai", "openai_compatible")
OPENAI_BASE_URL = "https://api.openai.com/v1"
# Sent as the key to OpenAI-compatible servers that need none. Never leave the key
# out: the OpenAI client would fall back to the server's own OPENAI_API_KEY.
NO_KEY = "none"
MAX_KEY_LENGTH = 4096
MAX_MODEL_LENGTH = 255
MAX_MODELS_LISTED = 500
DAY_MS = 24 * 60 * 60 * 1000
_NONCE = bindings.crypto_aead_xchacha20poly1305_ietf_NPUBBYTES
_MODEL_TIMEOUT = _http.Timeout(300.0, connect=10.0)


class ProviderBlocked(_http.TransportError):  # type: ignore[misc]
    """The base URL's host isn't allowed (it resolves to a non-public address)."""


@dataclass(frozen=True)
class LlmProvider:
    """A person's provider, decrypted and ready to run a model on."""

    user_id: str
    provider: ProviderName
    model: str
    base_url: str
    api_key: str | None = field(repr=False)
    # Requests must go to public addresses only (a base URL the person entered).
    public_only: bool = False


def _public_only_error(host: str) -> ProviderBlocked:
    return ProviderBlocked(f"{host} is not a public address")


class PublicOnlyTransport(_http.AsyncBaseTransport):  # type: ignore[misc]
    """Refuses requests to hosts that resolve to private, loopback or other
    non-public addresses, then hands the request to ``inner``."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def resolve(self, host: str, port: int) -> list[str]:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port)
        return [str(info[4][0]) for info in infos]

    async def handle_async_request(self, request: Any) -> Any:
        url = request.url
        if url.scheme != "https":
            raise ProviderBlocked("only https base URLs are allowed")
        host = url.host
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                resolved = await self.resolve(host, url.port or 443)
            except OSError as exc:
                raise _http.ConnectError(f"could not resolve {host}: {exc}") from exc
            addresses = [ipaddress.ip_address(a.split("%", 1)[0]) for a in resolved]
        if not addresses or not all(a.is_global for a in addresses):
            raise _public_only_error(host)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def _bad(message: str) -> MatrixError:
    return MatrixError(400, ErrCode.INVALID_PARAM, message)


class LlmProviderService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        # Tests send provider requests to an ASGI app instead (see route_to_app).
        self._test_app: Any = None
        self._key: bytes | None = None
        self._clients: dict[bool, Any] = {}

    @property
    def settings(self) -> Any:
        return self.server.settings.agents

    # --- encryption --------------------------------------------------------------------

    @property
    def available(self) -> bool:
        """Whether people can save providers (the server has a credentials key)."""
        return bool(self.settings.has_credentials_key)

    def _secret(self) -> bytes:
        if self._key is None:
            settings = self.settings
            if settings.credentials_key is not None:
                text = settings.credentials_key.get_secret_value()
            elif settings.credentials_key_file is not None:
                text = settings.credentials_key_file.read_text()
            else:
                raise RuntimeError("agents.credentials_key is not set")
            try:
                key = base64.b64decode(text.strip(), validate=True)
            except (binascii.Error, ValueError):
                key = b""
            if len(key) != bindings.crypto_aead_xchacha20poly1305_ietf_KEYBYTES:
                raise RuntimeError(
                    "agents.credentials_key must be 32 bytes, base64-encoded "
                    "(`openssl rand -base64 32`)"
                )
            self._key = key
        return self._key

    def check_key(self) -> None:
        """Raise if the credentials key is missing or malformed (at startup)."""
        self._secret()

    def encrypt(self, user_id: str, api_key: str) -> bytes:
        nonce = os.urandom(_NONCE)
        sealed = bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(
            api_key.encode(), user_id.encode(), nonce, self._secret()
        )
        return nonce + sealed

    def decrypt(self, user_id: str, blob: bytes) -> str:
        plain = bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(
            blob[_NONCE:], user_id.encode(), blob[:_NONCE], self._secret()
        )
        return bytes(plain).decode()

    # --- what people may choose ----------------------------------------------------------

    def options(self) -> dict[str, Any]:
        settings = self.settings
        providers: list[str] = []
        if settings.openai:
            providers.append("openai")
        if settings.allowed_base_urls or settings.allow_public_base_urls:
            providers.append("openai_compatible")
        return {
            "providers": providers,
            "base_urls": list(settings.allowed_base_urls),
            "custom_base_urls": settings.allow_public_base_urls,
        }

    def check_endpoint(self, provider: str, base_url: str | None) -> tuple[str, bool]:
        """The base URL to use, and whether requests must go to public addresses only."""
        settings = self.settings
        if provider == "openai":
            if not settings.openai:
                raise _bad("OpenAI isn't available on this server")
            return OPENAI_BASE_URL, False
        if provider != "openai_compatible":
            raise _bad(f"provider must be one of {', '.join(PROVIDERS)}")
        if not base_url or not isinstance(base_url, str):
            raise _bad("Enter the server's base URL")
        url = base_url.strip().rstrip("/")
        if url in settings.allowed_base_urls:
            return url, False
        if not settings.allow_public_base_urls:
            raise _bad("That base URL isn't one this server allows")
        try:
            parsed = httpx.URL(url)
        except (httpx.InvalidURL, ValueError):
            raise _bad("The base URL isn't a valid URL") from None
        if parsed.scheme != "https" or not parsed.host:
            raise _bad("The base URL must start with https://")
        if parsed.userinfo or parsed.query or parsed.fragment:
            raise _bad("The base URL can't have a user name, query or fragment")
        try:
            address = ipaddress.ip_address(parsed.host)
        except ValueError:
            pass
        else:
            if not address.is_global:
                raise _bad("The base URL must point at a public address")
        return url, True

    # --- stored providers ----------------------------------------------------------------

    async def _row(self, session: AsyncSession, user_id: str) -> UserLlmProvider | None:
        return await session.get(UserLlmProvider, user_id)

    async def load(self, user_id: str) -> LlmProvider | None:
        """The person's provider, or None if they have none that can be used now."""
        if not self.available:
            return None
        async with self.server.db.read() as session:
            row = await self._row(session, user_id)
        if row is None:
            return None
        try:
            base_url, public_only = self.check_endpoint(row.provider, row.base_url)
        except MatrixError:
            logger.info("%s's LLM provider is no longer allowed here", user_id)
            return None
        api_key = None
        if row.api_key_encrypted is not None:
            try:
                api_key = self.decrypt(user_id, row.api_key_encrypted)
            except CryptoError:
                logger.warning(
                    "can't decrypt %s's API key: was the credentials key changed?", user_id
                )
                return None
        return LlmProvider(
            user_id=user_id,
            provider=row.provider,  # type: ignore[arg-type]
            model=row.model,
            base_url=base_url,
            api_key=api_key,
            public_only=public_only,
        )

    def describe(self, row: UserLlmProvider, *, hint: bool = True) -> dict[str, Any]:
        usable = True
        try:
            self.check_endpoint(row.provider, row.base_url)
            if row.api_key_encrypted is not None:
                self.decrypt(row.user_id, row.api_key_encrypted)
        except (MatrixError, CryptoError, RuntimeError):
            usable = False
        out: dict[str, Any] = {
            "provider": row.provider,
            "model": row.model,
            "base_url": row.base_url,
            "has_api_key": row.api_key_encrypted is not None,
            "updated_ts": row.updated_ts,
            "usable": usable,
        }
        if hint:
            out["api_key_hint"] = row.api_key_hint
        return out

    async def get(self, user_id: str) -> dict[str, Any] | None:
        async with self.server.db.read() as session:
            row = await self._row(session, user_id)
        return self.describe(row) if row is not None else None

    def _require_available(self) -> None:
        if not self.available:
            raise MatrixError(
                403, ErrCode.FORBIDDEN, "This server doesn't let people set up AI providers"
            )

    @staticmethod
    def _check_model(model: Any) -> str:
        if not isinstance(model, str) or not model.strip():
            raise _bad("Choose a model")
        name: str = model.strip()
        if len(name) > MAX_MODEL_LENGTH or any(ord(c) < 32 for c in name):
            raise _bad("That isn't a valid model name")
        return name

    @staticmethod
    def _check_api_key(api_key: Any) -> str:
        if not isinstance(api_key, str):
            raise _bad("api_key must be a string")
        key: str = api_key.strip()
        if len(key) > MAX_KEY_LENGTH or any(ord(c) < 33 for c in key):
            raise _bad("That isn't a valid API key")
        return key

    async def _resolve_key(
        self,
        session: AsyncSession,
        user_id: str,
        provider: str,
        base_url: str,
        api_key: Any,
    ) -> tuple[str | None, bytes | None, str | None]:
        """(plain key, encrypted key, hint) for a request that may leave the key out.

        Left out (None): keep the saved key, but only for the same provider and
        base URL, so a saved key is never sent somewhere new. An empty string:
        no key (OpenAI-compatible servers only).
        """
        if api_key is None:
            row = await self._row(session, user_id)
            if row is not None and row.provider == provider:
                saved_url = row.base_url or OPENAI_BASE_URL
                if saved_url.rstrip("/") == base_url and row.api_key_encrypted is not None:
                    try:
                        plain = self.decrypt(user_id, row.api_key_encrypted)
                    except CryptoError:
                        raise _bad(
                            "Your saved API key can't be read any more: enter it again"
                        ) from None
                    return plain, row.api_key_encrypted, row.api_key_hint
            if provider == "openai":
                raise _bad("Enter your API key")
            return None, None, None
        key = self._check_api_key(api_key)
        if not key:
            if provider == "openai":
                raise _bad("Enter your API key")
            return None, None, None
        hint = key[-4:] if len(key) >= 8 else None
        return key, self.encrypt(user_id, key), hint

    async def save(
        self, user_id: str, provider: Any, model: Any, base_url: Any, api_key: Any
    ) -> dict[str, Any]:
        self._require_available()
        url, _public = self.check_endpoint(str(provider), base_url)
        model = self._check_model(model)
        now = now_ms()
        async with self.server.transaction() as session:
            _plain, sealed, hint = await self._resolve_key(
                session, user_id, str(provider), url, api_key
            )
            row = await self._row(session, user_id)
            if row is None:
                row = UserLlmProvider(user_id=user_id, created_ts=now)
                session.add(row)
            row.provider = str(provider)
            row.model = model
            row.base_url = None if provider == "openai" else url
            row.api_key_encrypted = sealed
            row.api_key_hint = hint
            row.updated_ts = now
        logger.info("%s set up an LLM provider (%s)", user_id, provider)
        return self.describe(row)

    async def remove(self, user_id: str) -> bool:
        async with self.server.transaction() as session:
            result = await session.execute(
                delete(UserLlmProvider).where(UserLlmProvider.user_id == user_id)
            )
        return bool(getattr(result, "rowcount", 0))

    async def configured_count(self, session: AsyncSession) -> int:
        return int(
            (await session.execute(select(func.count()).select_from(UserLlmProvider))).scalar_one()
        )

    async def usage(self, user_id: str, days: int = 30) -> dict[str, Any]:
        """What agents spent on the person's provider in the last ``days`` days."""
        since = now_ms() - days * DAY_MS
        async with self.server.db.read() as session:
            runs, input_tokens, output_tokens = (
                await session.execute(
                    select(
                        func.count(),
                        func.coalesce(func.sum(AgentRun.input_tokens), 0),
                        func.coalesce(func.sum(AgentRun.output_tokens), 0),
                    ).where(
                        AgentRun.requester == user_id,
                        AgentRun.paid_by == "user",
                        AgentRun.created_ts >= since,
                    )
                )
            ).one()
        return {
            "days": days,
            "runs": int(runs),
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
        }

    # --- talking to providers ------------------------------------------------------------

    def route_to_app(self, app: Any) -> None:
        """Send every request to providers to this ASGI app (for tests)."""
        self._test_app = app
        self._clients = {}

    def client(self, public_only: bool) -> Any:
        """The HTTP client (of the OpenAI SDK's family) for requests to providers."""
        client = self._clients.get(public_only)
        if client is None:
            inner = (
                _http.ASGITransport(app=self._test_app)
                if self._test_app is not None
                else _http.AsyncHTTPTransport()
            )
            transport = PublicOnlyTransport(inner) if public_only else inner
            client = _http.AsyncClient(transport=transport, timeout=_MODEL_TIMEOUT)
            self._clients[public_only] = client
        return client

    async def list_models(
        self, user_id: str, provider: Any, base_url: Any, api_key: Any
    ) -> list[str]:
        """Ask the provider which models it has, which also checks the key works."""
        self._require_available()
        url, public_only = self.check_endpoint(str(provider), base_url)
        async with self.server.db.read() as session:
            plain, _sealed, _hint = await self._resolve_key(
                session, user_id, str(provider), url, api_key
            )
        headers = {"Authorization": f"Bearer {plain or NO_KEY}"}
        try:
            resp = await self.client(public_only).get(
                f"{url}/models", headers=headers, timeout=self.settings.test_timeout_seconds
            )
        except ProviderBlocked as exc:
            raise _bad(f"The base URL isn't allowed: {exc}") from None
        except _http.HTTPError as exc:
            raise MatrixError(
                400, ErrCode.UNKNOWN, f"Couldn't reach the provider: {exc or type(exc).__name__}"
            ) from None
        if resp.status_code != 200:
            raise MatrixError(
                400,
                ErrCode.UNKNOWN,
                f"The provider answered {resp.status_code}: {_error_text(resp)}",
                status=resp.status_code,
            )
        try:
            data = resp.json().get("data", [])
            models = sorted({str(m["id"]) for m in data if isinstance(m, dict) and "id" in m})
        except (ValueError, AttributeError, TypeError):
            raise MatrixError(
                400, ErrCode.UNKNOWN, "The provider's answer wasn't a list of models"
            ) from None
        return models[:MAX_MODELS_LISTED]

    def build_model(self, provider: LlmProvider) -> Any:
        """A Pydantic AI model that runs on the person's provider."""
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        return OpenAIChatModel(
            provider.model,
            provider=OpenAIProvider(
                base_url=provider.base_url,
                api_key=provider.api_key or NO_KEY,
                http_client=self.client(provider.public_only),
            ),
        )

    async def close(self) -> None:
        clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            await client.aclose()


def _error_text(resp: Any) -> str:
    try:
        body = resp.json()
        error = body.get("error") if isinstance(body, dict) else None
        message = error.get("message") if isinstance(error, dict) else error
        text = str(message or body)
    except ValueError:
        text = resp.text
    text = " ".join(text.split())
    return text[:200] or resp.reason_phrase
