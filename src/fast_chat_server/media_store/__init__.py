"""Where media files live: a small interface with one backend per storage system.

``MediaService`` decides what to store and under which key; a ``MediaStore`` only
moves bytes. Keys are ``/``-separated relative paths such as ``Ab/AbX3kq...``; each
backend maps them to its own layout (a path under a directory, an object key).
"""

from __future__ import annotations

from fast_chat_server.media_store.base import MediaStore, StoredFile, check_key
from fast_chat_server.media_store.local import LocalStore

__all__ = ["LocalStore", "MediaStore", "StoredFile", "check_key"]
