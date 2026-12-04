"""fast-chat-server: a Matrix homeserver as a mountable FastAPI sub-application."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__version__ = "0.1.0.dev0"

__all__ = ["MatrixServer", "Settings", "__version__"]

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer
    from fast_chat_server.settings import Settings


def __getattr__(name: str) -> Any:
    # Lazy so that `fast_chat_server.core` can be imported without FastAPI/SQLAlchemy.
    if name == "MatrixServer":
        from fast_chat_server.app import MatrixServer

        return MatrixServer
    if name == "Settings":
        from fast_chat_server.settings import Settings

        return Settings
    raise AttributeError(name)
