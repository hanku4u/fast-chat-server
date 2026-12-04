from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from fast_chat_server import __version__

router = APIRouter()


@router.get("/v1/version")
async def version() -> dict[str, Any]:
    return {"server": {"name": "fast-chat-server", "version": __version__}}
