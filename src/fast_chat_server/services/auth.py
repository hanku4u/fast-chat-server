"""Accounts, devices, access/refresh tokens and short-lived login tokens.

Tokens are random strings with a recognisable prefix; only their SHA-256 is
stored, so a database leak doesn't leak working tokens.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import delete, select, update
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
    from sqlalchemy.engine import CursorResult

    from fast_chat_server.app import MatrixServer

LOGIN_TOKEN_TTL_MS = 2 * 60 * 1000


# Words for temporary users' names (auth.dev_login): @dev-curious-otter-4821.
_DEV_ADJECTIVES = (
    "brave",
    "calm",
    "clever",
    "curious",
    "eager",
    "gentle",
    "happy",
    "jolly",
    "kind",
    "lively",
    "lucky",
    "merry",
    "nimble",
    "quick",
    "quiet",
    "sunny",
    "swift",
    "witty",
)
_DEV_ANIMALS = (
    "badger",
    "beaver",
    "falcon",
    "ferret",
    "fox",
    "heron",
    "koala",
    "lynx",
    "marten",
    "otter",
    "owl",
    "panda",
    "puffin",
    "rabbit",
    "raven",
    "seal",
    "tiger",
    "wombat",
)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


class _RefreshRace(Exception):
    """Another request rotated the same refresh token first (rolls back the transaction)."""

    def __init__(self, user_id: str, device_id: str) -> None:
        super().__init__(user_id, device_id)
        self.user_id = user_id
        self.device_id = device_id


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
            # A soft logout only if the client can refresh the token.
            raise MatrixError(
                401,
                ErrCode.UNKNOWN_TOKEN,
                "Access token has expired",
                soft_logout=access.refresh_token_id is not None,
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
        new_login: bool = True,
    ) -> dict[str, Any]:
        """Tokens for a device, created if it doesn't exist.

        ``new_login``: a login (not a refresh). Logging in to an existing device
        replaces its tokens, so whoever held them is signed out.
        """
        device_id = device_id or random_string(10).upper()
        existing = await session.get(Device, (user_id, device_id))
        if existing is not None and new_login:
            await self._delete_device_tokens(session, user_id, device_id)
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

        auth = self.server.settings.auth
        lifetime_s = (
            auth.access_token_lifetime_seconds
            if want_refresh
            else auth.non_refreshable_token_lifetime_seconds
        )
        lifetime_ms = lifetime_s * 1000 if lifetime_s is not None else None
        access = _new_token("fcs")
        session.add(
            AccessToken(
                token_hash=hash_token(access),
                user_id=user_id,
                device_id=device_id,
                created_ts=now_ms(),
                expires_ts=now_ms() + lifetime_ms if lifetime_ms is not None else None,
                refresh_token_id=refresh_id,
            )
        )
        result["access_token"] = access
        if lifetime_ms is not None:
            result["expires_in_ms"] = lifetime_ms
        return result

    async def refresh(self, refresh_token: str) -> dict[str, Any]:
        reused: tuple[str, str] | None = None
        tokens: dict[str, Any] = {}
        try:
            tokens, reused = await self._rotate(refresh_token)
        except _RefreshRace as race:
            reused = (race.user_id, race.device_id)
        if reused is not None:
            async with self.server.transaction() as session:
                await self._delete_device_tokens(session, *reused)
            raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Refresh token already used")
        return {k: v for k, v in tokens.items() if k not in ("user_id", "device_id")}

    async def _rotate(self, refresh_token: str) -> tuple[dict[str, Any], tuple[str, str] | None]:
        """New tokens for a refresh token, or the device to sign out if it was reused."""
        reused: tuple[str, str] | None = None
        tokens: dict[str, Any] = {}
        async with self.server.transaction() as session:
            row = (
                await session.execute(
                    select(RefreshToken).where(RefreshToken.token_hash == hash_token(refresh_token))
                )
            ).scalar_one_or_none()
            if row is None:
                raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Unknown refresh token")
            if row.next_token_id is not None:
                # Reuse of a consumed refresh token: assume theft and end the device
                # session (committed below, outside this transaction).
                reused = (row.user_id, row.device_id)
            else:
                user = await session.get(User, row.user_id)
                if user is None or user.is_deactivated:
                    raise MatrixError(401, ErrCode.UNKNOWN_TOKEN, "Account has been deactivated")
                tokens = await self.issue_tokens(
                    session,
                    row.user_id,
                    device_id=row.device_id,
                    want_refresh=True,
                    new_login=False,
                )
                new_id = await session.scalar(
                    select(RefreshToken.id).where(
                        RefreshToken.token_hash == hash_token(tokens["refresh_token"])
                    )
                )
                # Rotate only if nobody else has: a concurrent refresh of the same token
                # finds next_token_id already set and counts as reuse.
                rotated = await session.execute(
                    update(RefreshToken)
                    .where(RefreshToken.id == row.id, RefreshToken.next_token_id.is_(None))
                    .values(next_token_id=new_id)
                    .execution_options(synchronize_session=False)
                )
                if cast("CursorResult[Any]", rotated).rowcount != 1:
                    raise _RefreshRace(row.user_id, row.device_id)
                # Old access tokens for the previous refresh token stop working.
                await session.execute(
                    delete(AccessToken).where(AccessToken.refresh_token_id == row.id)
                )
        return tokens, reused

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
        value = await self.server.bus.cache.pop(key)
        if value is None:
            raise MatrixError(403, ErrCode.FORBIDDEN, "Invalid or expired login token")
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

    async def create_dev_user(self, session: AsyncSession) -> str:
        """A new temporary user with a random, readable name (auth.dev_login only)."""
        server_name = self.server.settings.server_name
        for _ in range(20):
            adjective = secrets.choice(_DEV_ADJECTIVES)
            animal = secrets.choice(_DEV_ANIMALS)
            localpart = f"dev-{adjective}-{animal}-{secrets.randbelow(9000) + 1000}"
            user_id = str(UserID.parse(f"@{localpart}:{server_name}", strict=True))
            if await session.get(User, user_id) is None:
                session.add(
                    User(
                        user_id=user_id,
                        display_name=f"{adjective.title()} {animal.title()}",
                        is_admin=False,
                        is_deactivated=False,
                        user_type="dev",
                        created_ts=now_ms(),
                    )
                )
                await session.flush()
                return user_id
        raise MatrixError(500, ErrCode.UNKNOWN, "Couldn't pick a free user name")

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
