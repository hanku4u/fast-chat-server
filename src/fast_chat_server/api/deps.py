from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, Request

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer


def get_server(request: Request) -> MatrixServer:
    """The MatrixServer that owns the sub-app handling this request."""
    server: MatrixServer = request.app.state.matrix_server
    return server


Server = Annotated["MatrixServer", Depends(get_server)]
