"""Password accounts (``auth.password_login``): hashing, user names, creating users.

Hashes use scrypt from the standard library (no extra dependency), stored as
``scrypt$<n>$<r>$<p>$<salt>$<hash>`` so the cost can be raised later without
breaking existing hashes. Hashing takes tens of milliseconds of CPU, so callers in
the event loop run it in a thread (``hash_password_async``, ``verify_password_async``).

These functions take a session and a server name rather than the server, so the
``fcs user`` commands can use them without starting a server.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
from functools import cache

from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.core.ids import InvalidIdError, UserID
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import User, UserPassword

# 16 MiB of memory and ~50 ms per hash on a typical server core.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
_KEY_LENGTH = 32
# Long enough for any passphrase, short enough that hashing it isn't a burden.
MAX_PASSWORD_LENGTH = 1024


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, dklen=_KEY_LENGTH, maxmem=128 * n * r * 2
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


@cache
def _dummy_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


async def hash_password_async(password: str) -> str:
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(password: str, stored: str | None) -> bool:
    """Check a password; with no stored hash, spend the same time and return False,
    so response times don't tell which user names exist."""
    if stored is None:
        await asyncio.to_thread(verify_password, password, _dummy_hash())
        return False
    return await asyncio.to_thread(verify_password, password, stored)


def check_new_password(password: object, min_length: int) -> str:
    if not isinstance(password, str) or not password:
        raise MatrixError(400, ErrCode.MISSING_PARAM, "password is required")
    if len(password) < min_length:
        raise MatrixError(
            400, ErrCode.WEAK_PASSWORD, f"The password must be at least {min_length} characters"
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise MatrixError(
            400,
            ErrCode.INVALID_PARAM,
            f"The password must be at most {MAX_PASSWORD_LENGTH} characters",
        )
    return password


def user_id_for(username: str, server_name: str) -> str:
    """``alice``, ``Alice`` or ``@alice:server_name`` -> ``@alice:server_name``.

    User names are case-insensitive: Matrix user IDs are lowercase.
    """
    name = username.strip()
    if name.startswith("@"):
        try:
            parsed = UserID.parse(name.lower())
        except (InvalidIdError, ValueError):
            raise MatrixError(400, ErrCode.INVALID_USERNAME, "Invalid user ID") from None
        if parsed.server_name != server_name:
            raise MatrixError(400, ErrCode.INVALID_USERNAME, "That user isn't on this server")
        name = parsed.localpart
    try:
        return str(UserID.parse(f"@{name.lower()}:{server_name}", strict=True))
    except (InvalidIdError, ValueError):
        raise MatrixError(
            400,
            ErrCode.INVALID_USERNAME,
            "User names may only contain letters, digits and . _ = - / +",
        ) from None


async def create_password_user(
    session: AsyncSession,
    user_id: str,
    password_hash: str,
    *,
    display_name: str | None = None,
    is_admin: bool = False,
) -> str:
    if await session.get(User, user_id) is not None:
        raise MatrixError(400, ErrCode.USER_IN_USE, "That user name is taken")
    now = now_ms()
    session.add(
        User(
            user_id=user_id,
            display_name=display_name or UserID.parse(user_id).localpart,
            is_admin=is_admin,
            is_deactivated=False,
            created_ts=now,
        )
    )
    # The user row first: user_passwords refers to it.
    await session.flush()
    session.add(UserPassword(user_id=user_id, password_hash=password_hash, updated_ts=now))
    await session.flush()
    return user_id


async def set_password(session: AsyncSession, user_id: str, password_hash: str) -> None:
    row = await session.get(UserPassword, user_id)
    if row is None:
        session.add(UserPassword(user_id=user_id, password_hash=password_hash, updated_ts=now_ms()))
    else:
        row.password_hash = password_hash
        row.updated_ts = now_ms()
    await session.flush()


async def stored_hash(session: AsyncSession, user_id: str) -> str | None:
    row = await session.get(UserPassword, user_id)
    return row.password_hash if row is not None else None
