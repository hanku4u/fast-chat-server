"""The bundled web client: the example Vue client, built into ``fast_chat_server/web``
when the package is built for release (``npm run build:package`` in
``examples/vue-client``). The standalone app (``MatrixServer.asgi_app``, used by
``fcs run``) serves it at ``/`` when ``web_client`` is on and the files are there.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

WEB_DIR = Path(__file__).parent / "web"


def bundled() -> bool:
    return (WEB_DIR / "index.html").is_file()


def routes(server: MatrixServer) -> list[BaseRoute]:
    """``/config.json`` for the client, then the client's files. Goes last: the mount
    at ``/`` matches every path."""

    async def config(request: Request) -> JSONResponse:
        # The Matrix API is on this same origin, at the root, unless public_baseurl
        # says where clients reach it (behind a proxy, under a path).
        base = server.settings.public_baseurl or str(request.base_url).rstrip("/")
        return JSONResponse(
            {
                "homeserver_url": base,
                "server_name": server.settings.server_name,
                "brand": server.settings.web_client_brand or server.settings.server_name,
            },
            headers={"Cache-Control": "no-store"},
        )

    return [
        Route("/config.json", config, methods=["GET"]),
        Mount("/", app=StaticFiles(directory=WEB_DIR, html=True), name="web"),
    ]
