"""The Prometheus scrape endpoint (``metrics.path``, on the host app's root)."""

from __future__ import annotations

import hmac
from typing import TYPE_CHECKING

from starlette.responses import PlainTextResponse, Response

if TYPE_CHECKING:
    from starlette.types import Receive, Scope, Send

    from fast_chat_server.app import MatrixServer


class MetricsEndpoint:
    """A bare ASGI app, routed at exactly ``metrics.path``; it handles every method."""

    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        response: Response
        token = self.server.settings.metrics.bearer_token
        headers = dict(scope["headers"])
        # Compare bytes: compare_digest rejects str with non-ASCII characters.
        given = headers.get(b"authorization", b"")
        if scope["method"] not in ("GET", "HEAD"):
            response = PlainTextResponse("Method not allowed", status_code=405)
        elif token is not None and not hmac.compare_digest(
            given, f"Bearer {token.get_secret_value()}".encode()
        ):
            response = PlainTextResponse(
                "Unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )
        else:
            body, content_type = self.server.metrics.render()
            response = Response(body, media_type=content_type)
        await response(scope, receive, send)
