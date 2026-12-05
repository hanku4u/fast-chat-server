from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.auth import Requester

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer


def get_server(request: Request) -> MatrixServer:
    """The MatrixServer that owns the sub-app handling this request."""
    server: MatrixServer = request.app.state.matrix_server
    return server


Server = Annotated["MatrixServer", Depends(get_server)]


def extract_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if header:
        scheme, _, token = header.partition(" ")
        if scheme.lower() == "bearer" and token:
            return token.strip()
    # Deprecated query parameter, still used by some clients.
    return request.query_params.get("access_token")


# Declares the access token in the OpenAPI docs, so Swagger UI shows an Authorize
# button and sends the token. It never rejects a request itself (auto_error=False):
# require_auth reads the token, from the header or the deprecated query parameter,
# and raises Matrix's own errors.
_access_token = HTTPBearer(
    auto_error=False,
    scheme_name="accessToken",
    description=(
        "A Matrix access token, from /login or the SSO flow. In the web client it is in "
        "the browser's local storage under the fcs.session: key."
    ),
)


async def require_auth(
    request: Request,
    _: Annotated[HTTPAuthorizationCredentials | None, Security(_access_token)] = None,
) -> Requester:
    token = extract_token(request)
    if not token:
        raise MatrixError(401, ErrCode.MISSING_TOKEN, "Missing access token")
    requester: Requester = await get_server(request).auth.authenticate(token)
    return requester


Auth = Annotated[Requester, Depends(require_auth)]


async def json_body(request: Request) -> dict[str, Any]:
    """Matrix bodies are free-form JSON objects; validate the shape here."""
    raw = await request.body()
    if not raw:
        return {}
    try:
        import json

        body = json.loads(raw)
    except ValueError:
        raise MatrixError(400, ErrCode.NOT_JSON, "Content not JSON.") from None
    if not isinstance(body, dict):
        raise MatrixError(400, ErrCode.BAD_JSON, "Body must be a JSON object")
    return body


Body = Annotated[dict[str, Any], Depends(json_body)]


def require_self(requester: Requester, user_id: str) -> None:
    if requester.user_id != user_id and not requester.is_admin:
        raise MatrixError(403, ErrCode.FORBIDDEN, "Cannot act on behalf of another user")
