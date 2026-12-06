"""Matrix error responses: ``{"errcode": "M_...", "error": "..."}``.

Each Matrix sub-app installs these handlers itself, so the host application's
own exception handlers never change the Matrix wire format.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class ErrCode(StrEnum):
    FORBIDDEN = "M_FORBIDDEN"
    UNKNOWN_TOKEN = "M_UNKNOWN_TOKEN"
    MISSING_TOKEN = "M_MISSING_TOKEN"
    USER_LOCKED = "M_USER_LOCKED"
    BAD_JSON = "M_BAD_JSON"
    NOT_JSON = "M_NOT_JSON"
    NOT_FOUND = "M_NOT_FOUND"
    LIMIT_EXCEEDED = "M_LIMIT_EXCEEDED"
    UNRECOGNIZED = "M_UNRECOGNIZED"
    UNKNOWN = "M_UNKNOWN"
    UNAUTHORIZED = "M_UNAUTHORIZED"
    USER_DEACTIVATED = "M_USER_DEACTIVATED"
    USER_IN_USE = "M_USER_IN_USE"
    INVALID_USERNAME = "M_INVALID_USERNAME"
    WEAK_PASSWORD = "M_WEAK_PASSWORD"
    ROOM_IN_USE = "M_ROOM_IN_USE"
    INVALID_ROOM_STATE = "M_INVALID_ROOM_STATE"
    UNSUPPORTED_ROOM_VERSION = "M_UNSUPPORTED_ROOM_VERSION"
    INCOMPATIBLE_ROOM_VERSION = "M_INCOMPATIBLE_ROOM_VERSION"
    BAD_STATE = "M_BAD_STATE"
    GUEST_ACCESS_FORBIDDEN = "M_GUEST_ACCESS_FORBIDDEN"
    MISSING_PARAM = "M_MISSING_PARAM"
    INVALID_PARAM = "M_INVALID_PARAM"
    TOO_LARGE = "M_TOO_LARGE"
    NOT_YET_UPLOADED = "M_NOT_YET_UPLOADED"
    EXCLUSIVE = "M_EXCLUSIVE"
    RESOURCE_LIMIT_EXCEEDED = "M_RESOURCE_LIMIT_EXCEEDED"


class MatrixError(Exception):
    def __init__(self, status_code: int, errcode: ErrCode | str, error: str, **extra: Any) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.errcode = str(errcode)
        self.error = error
        self.extra = extra

    def to_dict(self) -> dict[str, Any]:
        return {"errcode": self.errcode, "error": self.error, **self.extra}


def _response(status_code: int, errcode: str, error: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"errcode": errcode, "error": error, **extra}, status_code=status_code)


async def _matrix_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, MatrixError)
    return JSONResponse(exc.to_dict(), status_code=exc.status_code)


async def _http_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code in (404, 405):
        return _response(exc.status_code, ErrCode.UNRECOGNIZED, "Unrecognized request")
    return _response(exc.status_code, ErrCode.UNKNOWN, str(exc.detail))


async def _validation_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = exc.errors()
    first = errors[0] if errors else {}
    location = first.get("loc", ())
    where = ".".join(str(part) for part in location[1:]) or "request"
    message = f"{where}: {first.get('msg', 'invalid')}"
    if location and location[0] == "body":
        if first.get("type") == "json_invalid":
            return _response(400, ErrCode.NOT_JSON, "Content not JSON.")
        return _response(400, ErrCode.BAD_JSON, message)
    if first.get("type") == "missing":
        return _response(400, ErrCode.MISSING_PARAM, message)
    return _response(400, ErrCode.INVALID_PARAM, message)


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return _response(500, ErrCode.UNKNOWN, "Internal server error")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(MatrixError, _matrix_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unhandled)
