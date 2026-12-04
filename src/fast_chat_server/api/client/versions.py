from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from fast_chat_server.api.deps import Server

router = APIRouter()


@router.get("/versions")
async def versions(server: Server) -> dict[str, Any]:
    return {"versions": list(server.settings.spec_versions), "unstable_features": {}}
