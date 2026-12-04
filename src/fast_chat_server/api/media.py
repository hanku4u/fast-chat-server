"""Media: authenticated client endpoints (``/_matrix/client/v1/media``) and the
legacy ``/_matrix/media/v3`` paths (upload, config; download only if enabled)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from fast_chat_server.api.deps import Auth, Server
from fast_chat_server.errors import ErrCode, MatrixError

client_router = APIRouter(prefix="/v1/media")
legacy_router = APIRouter(prefix="/v3")

# Served types that browsers may render inline; everything else is an attachment.
INLINE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "text/plain",
    "audio/mpeg",
    "audio/ogg",
    "video/mp4",
    "video/webm",
}


def _config(server: Server) -> dict[str, Any]:
    return {"m.upload.size": server.settings.media.max_upload_bytes}


async def _download(
    server: Server, server_name: str, media_id: str, filename: str | None = None
) -> FileResponse:
    row, path = await server.media.get(server_name, media_id)
    name = filename or row.upload_name
    content_type = row.content_type
    disposition = "inline" if content_type in INLINE_TYPES else "attachment"
    headers = {
        "Content-Security-Policy": "sandbox; default-src 'none'; script-src 'none'; "
        "plugin-types application/pdf; style-src 'unsafe-inline'; media-src 'self'; "
        "object-src 'self';",
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Content-Disposition": f"{disposition}; filename*=utf-8''{quote(name)}"
        if name
        else disposition,
    }
    return FileResponse(path, media_type=content_type, headers=headers)


@client_router.get("/config")
async def client_config(server: Server, requester: Auth) -> dict[str, Any]:
    return _config(server)


@client_router.get("/download/{server_name}/{media_id}")
@client_router.get("/download/{server_name}/{media_id}/{filename}")
async def client_download(
    server: Server, requester: Auth, server_name: str, media_id: str, filename: str | None = None
) -> FileResponse:
    return await _download(server, server_name, media_id, filename)


@client_router.get("/thumbnail/{server_name}/{media_id}")
async def client_thumbnail(
    server: Server, requester: Auth, server_name: str, media_id: str
) -> FileResponse:
    return await _download(server, server_name, media_id)


@legacy_router.get("/config")
async def legacy_config(server: Server, requester: Auth) -> dict[str, Any]:
    return _config(server)


@legacy_router.post("/upload")
async def upload(
    server: Server, requester: Auth, request: Request, filename: str | None = None
) -> dict[str, Any]:
    max_bytes = server.settings.media.max_upload_bytes
    length = request.headers.get("content-length")
    if length and int(length) > max_bytes:
        raise MatrixError(413, ErrCode.TOO_LARGE, "Upload is too large")
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > max_bytes:
            raise MatrixError(413, ErrCode.TOO_LARGE, "Upload is too large")
    content_uri = await server.media.upload(
        requester.user_id,
        bytes(data),
        request.headers.get("content-type", "application/octet-stream"),
        filename,
    )
    return {"content_uri": content_uri}


@legacy_router.get("/download/{server_name}/{media_id}")
@legacy_router.get("/download/{server_name}/{media_id}/{filename}")
async def legacy_download(
    server: Server, server_name: str, media_id: str, filename: str | None = None
) -> FileResponse:
    if not server.settings.media.allow_unauthenticated_download:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Use /_matrix/client/v1/media/download")
    return await _download(server, server_name, media_id, filename)
