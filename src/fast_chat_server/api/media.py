"""Media: authenticated client endpoints (``/_matrix/client/v1/media``) and the
legacy ``/_matrix/media/v3`` paths (upload, config; download only if enabled)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse

from fast_chat_server.api.deps import Auth, Server
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.util import int_param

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


def content_disposition(content_type: str, name: str | None) -> str:
    """``inline`` for types browsers may render, else ``attachment``; with the name."""
    disposition = "inline" if content_type in INLINE_TYPES else "attachment"
    return f"{disposition}; filename*=utf-8''{quote(name)}" if name else disposition


def safe_content_type(content_type: str) -> str:
    """The stored type, unless it couldn't be sent as a header value."""
    if not content_type or any(c in content_type for c in "\r\n\0"):
        return "application/octet-stream"
    return content_type


async def _download(
    server: Server,
    server_name: str,
    media_id: str,
    filename: str | None = None,
    *,
    allow_remote: bool = True,
) -> Response:
    row, stored = await server.media.get(server_name, media_id, allow_remote=allow_remote)
    content_type = safe_content_type(row.content_type)
    headers = {
        "Content-Security-Policy": "sandbox; default-src 'none'; script-src 'none'; "
        "plugin-types application/pdf; style-src 'unsafe-inline'; media-src 'self'; "
        "object-src 'self';",
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Content-Disposition": content_disposition(content_type, filename or row.upload_name),
    }
    if stored.path is None:
        key = server.media.key_for(server_name, media_id)
        url = await server.media.store.download_url(
            key, content_type, headers["Content-Disposition"]
        )
        if url is not None:
            # A presigned URL: short-lived, so it must not be cached.
            return RedirectResponse(url, 307, headers={"Cache-Control": "no-store"})
    if stored.path is not None:
        # On local disk: FileResponse adds range requests (seeking in videos).
        return FileResponse(stored.path, media_type=content_type, headers=headers)
    headers["Content-Length"] = str(stored.size)
    return StreamingResponse(stored.chunks(), media_type=content_type, headers=headers)


@client_router.get("/config")
async def client_config(server: Server, requester: Auth) -> dict[str, Any]:
    return _config(server)


@client_router.get("/download/{server_name}/{media_id}")
@client_router.get("/download/{server_name}/{media_id}/{filename}")
async def client_download(
    server: Server, requester: Auth, server_name: str, media_id: str, filename: str | None = None
) -> Response:
    return await _download(server, server_name, media_id, filename)


@client_router.get("/thumbnail/{server_name}/{media_id}")
async def client_thumbnail(
    server: Server, requester: Auth, server_name: str, media_id: str
) -> Response:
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
    if length and int_param(length, "Content-Length", 0) > max_bytes:
        raise MatrixError(413, ErrCode.TOO_LARGE, "Upload is too large")
    # Streamed to a temporary file; the size limit is enforced as it arrives.
    content_uri = await server.media.upload(
        requester.user_id,
        request.stream(),
        request.headers.get("content-type", "application/octet-stream"),
        filename,
    )
    return {"content_uri": content_uri}


@legacy_router.get("/download/{server_name}/{media_id}")
@legacy_router.get("/download/{server_name}/{media_id}/{filename}")
async def legacy_download(
    server: Server,
    server_name: str,
    media_id: str,
    filename: str | None = None,
    allow_remote: bool = True,
) -> Response:
    if not server.settings.media.allow_unauthenticated_download:
        raise MatrixError(404, ErrCode.NOT_FOUND, "Use /_matrix/client/v1/media/download")
    # Servers falling back to this path send allow_remote=false: serve only what we have.
    return await _download(server, server_name, media_id, filename, allow_remote=allow_remote)
