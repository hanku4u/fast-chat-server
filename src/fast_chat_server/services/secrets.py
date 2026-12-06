"""Encrypting the secrets people save for agents: API keys for their own LLM
providers, and tokens for their connections to company services.

XChaCha20-Poly1305 with ``agents.credentials_key``. Each secret is bound to what it
belongs to (the user, and the service for connections) as associated data, so a
row copied to another user or service in the database can't be decrypted there.
"""

from __future__ import annotations

import base64
import binascii
import os
from typing import TYPE_CHECKING

from nacl import bindings

if TYPE_CHECKING:
    from fast_chat_server.settings import AgentSettings

_NONCE = bindings.crypto_aead_xchacha20poly1305_ietf_NPUBBYTES
_KEY_BYTES = bindings.crypto_aead_xchacha20poly1305_ietf_KEYBYTES


class SecretBox:
    def __init__(self, settings: AgentSettings) -> None:
        self.settings = settings
        self._key: bytes | None = None

    @property
    def available(self) -> bool:
        """Whether the server has a credentials key, so people can save secrets."""
        return bool(self.settings.has_credentials_key)

    def _secret(self) -> bytes:
        if self._key is None:
            settings = self.settings
            if settings.credentials_key is not None:
                text = settings.credentials_key.get_secret_value()
            elif settings.credentials_key_file is not None:
                text = settings.credentials_key_file.read_text()
            else:
                raise RuntimeError("agents.credentials_key is not set")
            try:
                key = base64.b64decode(text.strip(), validate=True)
            except (binascii.Error, ValueError):
                key = b""
            if len(key) != _KEY_BYTES:
                raise RuntimeError(
                    "agents.credentials_key must be 32 bytes, base64-encoded "
                    "(`openssl rand -base64 32`)"
                )
            self._key = key
        return self._key

    def check(self) -> None:
        """Raise if the credentials key is missing or malformed (at startup)."""
        self._secret()

    def seal(self, associated: str, plain: str) -> bytes:
        nonce = os.urandom(_NONCE)
        sealed = bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(
            plain.encode(), associated.encode(), nonce, self._secret()
        )
        return nonce + sealed

    def open(self, associated: str, blob: bytes) -> str:
        """Raises ``nacl.exceptions.CryptoError`` if the key changed or the row was
        tampered with or moved."""
        plain = bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(
            blob[_NONCE:], associated.encode(), blob[:_NONCE], self._secret()
        )
        return bytes(plain).decode()
