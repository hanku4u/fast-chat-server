"""Outbound federation requests: discovery and ``X-Matrix`` request signing."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

import httpx

from fast_chat_server.core.canonical_json import encode_canonical_json
from fast_chat_server.core.ids import parse_server_name
from fast_chat_server.core.signing import sign_json

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

DISCOVERY_TTL_S = 3600


def endpoint_label(path: str) -> str:
    """``/_matrix/federation/v1/send/123`` -> ``/_matrix/federation/v1/send`` (no IDs)."""
    return "/".join(path.split("?", 1)[0].split("/")[:5])


class FederationError(Exception):
    def __init__(
        self, destination: str, message: str, status: int | None = None, body: Any = None
    ) -> None:
        super().__init__(f"{destination}: {message}")
        self.destination = destination
        self.status = status
        self.body = body

    @property
    def errcode(self) -> str | None:
        return self.body.get("errcode") if isinstance(self.body, dict) else None


def q(value: str) -> str:
    """Quote a path segment (room IDs, event IDs, user IDs)."""
    return quote(value, safe="")


class FederationClient:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server
        self._discovered: dict[str, tuple[str, float]] = {}

    # --- discovery ----------------------------------------------------------------------

    async def base_url(self, server_name: str) -> str:
        """Where to reach ``server_name``.

        Order: ``federation.servers`` config, an explicit port or IP literal,
        ``/.well-known/matrix/server``, then ``https://<name>:8448``. SRV records
        are not consulted (department servers publish well-known or are listed
        in config).
        """
        static = self.server.settings.federation.servers.get(server_name)
        if static:
            return static.rstrip("/")
        cached = self._discovered.get(server_name)
        if cached and time.monotonic() - cached[1] < DISCOVERY_TTL_S:
            return cached[0]
        host, port = parse_server_name(server_name)
        url = f"https://{host}:{port or 8448}"
        if port is None and not host.startswith("[") and not host.replace(".", "").isdigit():
            try:
                resp = await self.server.http.get(
                    f"https://{host}/.well-known/matrix/server", timeout=10.0
                )
                delegated = resp.json().get("m.server") if resp.status_code == 200 else None
                if isinstance(delegated, str) and delegated:
                    d_host, d_port = parse_server_name(delegated)
                    url = f"https://{d_host}:{d_port or 8448}"
            except (httpx.HTTPError, ValueError):
                pass
        self._discovered[server_name] = (url, time.monotonic())
        return url

    # --- requests -----------------------------------------------------------------------

    def authorization(self, method: str, destination: str, uri: str, content: Any = None) -> str:
        settings = self.server.settings
        request: dict[str, Any] = {
            "method": method,
            "uri": uri,
            "origin": settings.server_name,
            "destination": destination,
        }
        if content is not None:
            request["content"] = content
        key = self.server.signing_key
        # Not strict: a transaction can carry PDUs of room versions 1-5, which may hold
        # floats and large integers. For anything else the bytes are the same.
        signed = sign_json(request, settings.server_name, key, strict=False)
        sig = signed["signatures"][settings.server_name][key.key_id]
        return (
            f'X-Matrix origin="{settings.server_name}",destination="{destination}",'
            f'key="{key.key_id}",sig="{sig}"'
        )

    async def request(
        self,
        method: str,
        destination: str,
        path: str,
        *,
        content: Any = None,
        query: dict[str, Any] | None = None,
        signed: bool = True,
        timeout: float = 30.0,
    ) -> Any:
        self._check_destination(destination)
        uri = path
        if query:
            uri += "?" + urlencode(query, doseq=True)
        headers = {"Content-Type": "application/json"}
        if signed:
            headers["Authorization"] = self.authorization(method, destination, uri, content)
        body = encode_canonical_json(content, strict=False) if content is not None else None
        endpoint = endpoint_label(path)
        metrics, tracing = self.server.metrics, self.server.tracing
        start = time.perf_counter()
        result = "error"
        with tracing.span(
            f"federation {method} {endpoint}",
            {"http.request.method": method, "server.address": destination},
            kind="client",
        ) as span:
            tracing.inject(headers)
            try:
                url = await self.base_url(destination) + uri
                resp = await self.server.http.request(
                    method, url, content=body, headers=headers, timeout=timeout
                )
                result = str(resp.status_code)
                if span is not None:
                    span.set_attribute("http.response.status_code", resp.status_code)
            except httpx.HTTPError as exc:
                raise FederationError(destination, f"request failed: {exc!r}") from exc
            finally:
                metrics.federation_requests.labels(destination, endpoint, result).inc()
                metrics.federation_duration.labels(destination, endpoint).observe(
                    time.perf_counter() - start
                )
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError):
            data = None
        if resp.status_code != 200:
            detail = data.get("error") if isinstance(data, dict) else None
            raise FederationError(
                destination,
                f"HTTP {resp.status_code} for {method} {path}" + (f": {detail}" if detail else ""),
                resp.status_code,
                data,
            )
        return data

    def _check_destination(self, destination: str) -> None:
        if not self.server.settings.federation.allows(destination):
            raise FederationError(destination, "federation with this server is not allowed")
        if destination == self.server.settings.server_name:
            raise FederationError(destination, "refusing to federate with ourselves")

    @asynccontextmanager
    async def stream(
        self,
        destination: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        signed: bool = True,
        timeout: float = 30.0,
    ) -> AsyncIterator[httpx.Response]:
        """GET ``path`` and yield the response with its body unread, whatever its
        status, for bodies too large to hold in memory (media). Transport errors,
        including while the caller reads the body, raise ``FederationError``."""
        self._check_destination(destination)
        uri = path
        if query:
            uri += "?" + urlencode(query, doseq=True)
        headers = {"Authorization": self.authorization("GET", destination, uri)} if signed else {}
        endpoint = endpoint_label(path)
        metrics, tracing = self.server.metrics, self.server.tracing
        start = time.perf_counter()
        result = "error"
        with tracing.span(
            f"federation GET {endpoint}",
            {"http.request.method": "GET", "server.address": destination},
            kind="client",
        ) as span:
            tracing.inject(headers)
            try:
                url = await self.base_url(destination) + uri
                async with self.server.http.stream(
                    "GET", url, headers=headers, timeout=timeout
                ) as resp:
                    result = str(resp.status_code)
                    if span is not None:
                        span.set_attribute("http.response.status_code", resp.status_code)
                    yield resp
            except httpx.HTTPError as exc:
                raise FederationError(destination, f"request failed: {exc!r}") from exc
            finally:
                metrics.federation_requests.labels(destination, endpoint, result).inc()
                metrics.federation_duration.labels(destination, endpoint).observe(
                    time.perf_counter() - start
                )

    async def get_json(self, destination: str, path: str, **kw: Any) -> Any:
        return await self.request("GET", destination, path, **kw)

    async def put_json(self, destination: str, path: str, content: Any, **kw: Any) -> Any:
        return await self.request("PUT", destination, path, content=content, **kw)

    async def post_json(self, destination: str, path: str, content: Any, **kw: Any) -> Any:
        return await self.request("POST", destination, path, content=content, **kw)
