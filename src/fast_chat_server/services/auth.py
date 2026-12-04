"""Accounts, devices, access/refresh tokens and short-lived login tokens.

Tokens are random strings with a recognisable prefix; only their SHA-256 is
stored, so a database leak doesn't leak working tokens.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from fast_chat_server.core.ids import UserID, normalize_localpart, random_string
from fast_chat_server.errors import ErrCode, MatrixError
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import (
    AccessToken,
    Device,
    RefreshToken,
    User,
    UserExternalId,
)

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

LOGIN_TOKEN_TTL_MS = 2 * 60 * 1000


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


@dataclass(frozen=True)
class Requester:
    user_id: str
    device_id: str
    token_id: int
    is_admin: bool


class AuthService:
    def __init__(self, server: MatrixServer) -> None:
        self.server = server

    # --- access tokens ---------------------------------------------------------------

    async def authenticate(self, token: str) -> Requester:
        async with self.server.db.read() as session:
            row = (
                await session.execute(
                    select(AccessToken, User)
                    .join(User, User.user_id == AccessToken.user_id)
                    .where(AccessToken.token_hash == hash_token(token))
                )
            ).one_or_none()
        if row is None:
            raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Unknown access token")
        access, user = row
        if access.expires_ts is not None and access.expires_ts <= now_ms():
            raise MatrixError(
                401, ErrCode.UNKNOWN_TOKEN, "Access token has expired", soft_logout=True
            )
        if user.is_deactivated:
            raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Account has been deactivated")
        return Requester(
            user_id=user.user_id,
            device_id=access.device_id,
            token_id=access.id,
            is_admin=user.is_admin,
        )

    async def issue_tokens(
        self,
        session: AsyncSession,
        user_id: str,
        *,
        device_id: str | None = None,
        device_display_name: str | None = None,
        want_refresh: bool = False,
    ) -> dict[str, Any]:
        device_id = device_id or random_string(10).upper()
        existing = await session.get(Device, (user_id, device_id))
        if existing is None:
            session.add(
                Device(
                    user_id=user_id,
                    device_id=device_id,
                    display_name=device_display_name,
                    last_seen_ts=now_ms(),
                )
            )
            await session.flush()
        elif device_display_name:
            existing.display_name = device_display_name

        refresh_id: int | None = None
        result: dict[str, Any] = {"user_id": user_id, "device_id": device_id}
        if want_refresh:
            refresh = _new_token("fcsr")
            row = RefreshToken(
                token_hash=hash_token(refresh),
                user_id=user_id,
                device_id=device_id,
                created_ts=now_ms(),
            )
            session.add(row)
            await session.flush()
            refresh_id = row.id
            result["refresh_token"] = refresh

        lifetime_ms = self.server.settings.auth.access_token_lifetime_seconds * 1000
        access = _new_token("fcs")
        session.add(
            AccessToken(
                token_hash=hash_token(access),
                user_id=user_id,
                device_id=device_id,
                created_ts=now_ms(),
                expires_ts=now_ms() + lifetime_ms if want_refresh else None,
                refresh_token_id=refresh_id,
            )
        )
        result["access_token"] = access
        if want_refresh:
            result["expires_in_ms"] = lifetime_ms
        return result

    async def refresh(self, refresh_token: str) -> dict[str, Any]:
        reused: tuple[str, str] | None = None
        async with self.server.transaction() as session:
            row = (
                await session.execute(
                    select(RefreshToken).where(RefreshToken.token_hash == hash_token(refresh_token))
                )
            ).scalar_one_or_none()
            if row is None:
                raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Unknown refresh token")
            if row.next_token_id is not None:
                # Reuse of a consumed refresh token: assume theft, end the device session
                # (committed below, outside the failing request).
                reused = (row.user_id, row.device_id)
        if reused is not None:
            async with self.server.transaction() as session:
                await self._delete_device_tokens(session, *reused)
            raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Refresh token already used")
        async with self.server.transaction() as session:
            row = (
                await session.execute(
                    select(RefreshToken).where(RefreshToken.token_hash == hash_token(refresh_token))
                )
            ).scalar_one()
            user = await session.get(User, row.user_id)
            if user is None or user.is_deactivated:
                raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Account has been deactivated")
            tokens = await self.issue_tokens(
                session, row.user_id, device_id=row.device_id, want_refresh=True
            )
            new_row = (
                await session.execute(
                    select(RefreshToken).where(
                        RefreshToken.token_hash == hash_token(tokens["refresh_token"])
                    )
                )
            ).scalar_one()
            row.next_token_id = new_row.id
            # Old access tokens for the previous refresh token stop working.
            await session.execute(delete(AccessToken).where(AccessToken.refresh_token_id == row.id))
        return {k: v for k, v in tokens.items() if k not in ("user_id", "device_id")}

    async def _delete_device_tokens(
        self, session: AsyncSession, user_id: str, device_id: str
    ) -> None:
        await session.execute(
            delete(AccessToken).where(
                AccessToken.user_id == user_id, AccessToken.device_id == device_id
            )
        )
        await session.execute(
            delete(RefreshToken).where(
                RefreshToken.user_id == user_id, RefreshToken.device_id == device_id
            )
        )

    async def delete_device(self, user_id: str, device_id: str) -> None:
        async with self.server.transaction() as session:
            await self._delete_device_tokens(session, user_id, device_id)
            await session.execute(
                delete(Device).where(Device.user_id == user_id, Device.device_id == device_id)
            )

    async def logout_all(self, user_id: str) -> None:
        async with self.server.transaction() as session:
            await session.execute(delete(AccessToken).where(AccessToken.user_id == user_id))
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))
            await session.execute(delete(Device).where(Device.user_id == user_id))

    # --- login tokens (SSO hand-off) ---------------------------------------------------

    async def create_login_token(self, user_id: str) -> str:
        token = _new_token("fcsl")
        await self.server.bus.cache.set(
            f"login_token:{hash_token(token)}", user_id.encode(), ttl_ms=LOGIN_TOKEN_TTL_MS
        )
        return token

    async def consume_login_token(self, token: str) -> str:
        key = f"login_token:{hash_token(token)}"
        value = await self.server.bus.cache.get(key)
        if value is None:
            raise MatrixError(403, ErrCode.FORBIDDEN, "Invalid or expired login token")
        await self.server.bus.cache.delete(key)
        return value.decode()

    # --- accounts --------------------------------------------------------------------

    async def provision_user(
        self,
        *,
        provider: str,
        subject: str,
        username: str,
        display_name: str | None,
        is_admin: bool,
        user_type: str | None = None,
    ) -> str:
        """Find or create the user for an external identity. Returns the user ID."""
        server_name = self.server.settings.server_name
        async with self.server.transaction() as session:
            existing = await session.get(UserExternalId, (provider, subject))
            if existing is not None:
                user = await session.get(User, existing.user_id)
                assert user is not None
                if user.is_deactivated:
                    raise MatrixError(403, ErrCode.USER_DEACTIVATED, "Account is deactivated")
                user.is_admin = is_admin
                return user.user_id

            base = normalize_localpart(username)
            localpart, suffix = base, 1
            while await session.get(User, str(UserID(localpart, server_name))) is not None:
                suffix += 1
                localpart = f"{base}-{suffix}"
            user_id = str(UserID(localpart, server_name))
            UserID.parse(user_id, strict=True)
            session.add(
                User(
                    user_id=user_id,
                    display_name=display_name or localpart,
                    is_admin=is_admin,
                    is_deactivated=False,
                    user_type=user_type,
                    created_ts=now_ms(),
                )
            )
            await session.flush()
            session.add(UserExternalId(provider=provider, subject=subject, user_id=user_id))
        return user_id

    async def ensure_local_user(
        self,
        session: AsyncSession,
        localpart: str,
        *,
        display_name: str | None = None,
        user_type: str | None = None,
        is_admin: bool = False,
    ) -> str:
        """Create a local user (agents, CLI-created users) if it doesn't exist."""
        user_id = str(UserID.parse(f"@{localpart}:{self.server.settings.server_name}", strict=True))
        user = await session.get(User, user_id)
        if user is None:
            session.add(
                User(
                    user_id=user_id,
                    display_name=display_name or localpart,
                    is_admin=is_admin,
                    is_deactivated=False,
                    user_type=user_type,
                    created_ts=now_ms(),
                )
            )
            await session.flush()
        return user_id
