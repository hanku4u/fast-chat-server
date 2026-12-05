"""Inbound request authentication: the ``X-Matrix`` Authorization header."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from fastapi import Depends, Request

from fast_chat_server.api.deps import Server
from fast_chat_server.core.ids import InvalidIdError, parse_server_name
from fast_chat_server.core.signing import SignatureError
from fast_chat_server.errors import ErrCode, MatrixError

_PARAM = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|[^,]*)')


def parse_x_matrix(header: str) -> dict[str, str]:
    scheme, _, params = header.partition(" ")
    if scheme.lower() != "x-matrix":
        raise ValueError("not an X-Matrix header")
    out = {}
    for name, value in _PARAM.findall(params):
        if value.startswith('"'):
            value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        out[name.lower()] = value
    return out


async def federation_origin(request: Request, server: Server) -> str:
    """Authenticate a federation request; returns the origin server name."""
    headers = request.headers.getlist("authorization")
    if not headers:
        raise MatrixError(401, ErrCode.UNAUTHORIZED, "Missing X-Matrix Authorization header")
    raw_path = request.scope.get("raw_path") or request.url.path.encode()
    uri = raw_path.decode("latin-1")
    if request.url.query:
        uri += "?" + request.url.query
    body = await request.body()
    content: Any = None
    if body:
        try:
            content = json.loads(body)
        except ValueError:
            raise MatrixError(400, ErrCode.NOT_JSON, "Body is not JSON") from None
    settings = server.settings
    last_error = "invalid signature"
    for header in headers:
        try:
            params = parse_x_matrix(header)
            origin = params["origin"]
            parse_server_name(origin)
            key_id, sig = params["key"], params["sig"]
        except (ValueError, KeyError, InvalidIdError):
            continue
        destination = params.get("destination")
        if destination is not None and destination != settings.server_name:
            last_error = "wrong destination"
            continue
        if not settings.federation.allows(origin):
            raise MatrixError(403, ErrCode.FORBIDDEN, "Federation with your server is not allowed")
        signed: dict[str, Any] = {
            "method": request.method,
            "uri": uri,
            "origin": origin,
            "destination": settings.server_name,
            "signatures": {origin: {key_id: sig}},
        }
        if content is not None:
            signed["content"] = content
        try:
            await server.federation.keyring.verify_json(signed, origin, strict=False)
        except SignatureError as exc:
            last_error = str(exc)
            continue
        server.federation.outbound.retry_now(origin)
        return origin
    raise MatrixError(401, ErrCode.UNAUTHORIZED, f"Federation auth failed: {last_error}")


Origin = Annotated[str, Depends(federation_origin)]
