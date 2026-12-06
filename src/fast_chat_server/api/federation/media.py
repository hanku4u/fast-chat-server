"""Federation media (spec v1.11): other servers download our users' uploads here.

Requests must be signed (``X-Matrix``) by a server that federation settings allow.
Only this server's own uploads are served, never copies of other servers' media.
Thumbnails return the original file, as the client endpoint does.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from fast_chat_server.api.deps import Server
from fast_chat_server.api.media import content_disposition, safe_content_type
from fast_chat_server.federation.auth import Origin
from fast_chat_server.federation.multipart import content_type_header, new_boundary, write_media

router = APIRouter()


async def _serve(server: Server, media_id: str) -> StreamingResponse:
    row, stored = await server.media.get_local(media_id)
    content_type = safe_content_type(row.content_type)
    headers = {
        "Content-Type": content_type,
        "Content-Disposition": content_disposition(content_type, row.upload_name),
    }
    boundary = new_boundary()
    return StreamingResponse(
        write_media(boundary, headers, stored.chunks()),
        media_type=content_type_header(boundary),
    )


@router.get("/v1/media/download/{media_id}")
async def download(server: Server, origin: Origin, media_id: str) -> StreamingResponse:
    return await _serve(server, media_id)


@router.get("/v1/media/thumbnail/{media_id}")
async def thumbnail(server: Server, origin: Origin, media_id: str) -> StreamingResponse:
    return await _serve(server, media_id)
