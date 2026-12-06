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
from fast_chat_server.services import passwords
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


async def delete_all_sessions(session: AsyncSession, user_id: str) -> None:
    """Sign a user out everywhere: every access token, refresh token and device."""
    await session.execute(delete(AccessToken).where(AccessToken.user_id == user_id))
    await session.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))
    await session.execute(delete(Device).where(Device.user_id == user_id))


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
            await delete_all_sessions(session, user_id)

    # --- passwords (auth.password_login) -----------------------------------------------

    async def check_password(self, username: str, password: str) -> str:
        """The user ID for a user name and password, or 403. Too many failures for one
        user name within auth.login_attempt_window_seconds lock it for the window."""
        config = self.server.settings.auth
        user_id = passwords.user_id_for(username, self.server.settings.server_name)
        key = f"login_failures:{user_id}"
        failures = int((await self.server.bus.cache.get(key)) or b"0")
        if failures >= config.login_attempts_per_window:
            raise MatrixError(
                429,
                ErrCode.LIMIT_EXCEEDED,
                "Too many failed sign-in attempts; try again later",
                retry_after_ms=config.login_attempt_window_seconds * 1000,
            )
        async with self.server.db.read() as session:
            user = await session.get(User, user_id)
            stored = await passwords.stored_hash(session, user_id) if user else None
        if not await passwords.verify_password_async(password, stored) or user is None:
            await self.server.bus.cache.set(
                key, str(failures + 1).encode(), ttl_ms=config.login_attempt_window_seconds * 1000
            )
            raise MatrixError(403, ErrCode.FORBIDDEN, "Invalid user name or password")
        if user.is_deactivated:
            raise MatrixError(403, ErrCode.USER_DEACTIVATED, "This account has been deactivated")
        await self.server.bus.cache.delete(key)
        return user_id

    async def register_password_user(
        self, username: str, password: object, display_name: str | None = None
    ) -> str:
        """Open registration: a new user with a password. Returns the user ID."""
        settings = self.server.settings
        user_id = passwords.user_id_for(username, settings.server_name)
        checked = passwords.check_new_password(password, settings.auth.password_min_length)
        password_hash = await passwords.hash_password_async(checked)
        async with self.server.transaction() as session:
            return await passwords.create_password_user(
                session, user_id, password_hash, display_name=display_name
            )

    async def change_password(
        self,
        user_id: str,
        new_password: object,
        *,
        logout_devices: bool,
        keep_device: str | None = None,
    ) -> None:
        """Set a new password. With logout_devices, every device but keep_device is
        signed out."""
        password = passwords.check_new_password(
            new_password, self.server.settings.auth.password_min_length
        )
        password_hash = await passwords.hash_password_async(password)
        async with self.server.transaction() as session:
            await passwords.set_password(session, user_id, password_hash)
            if logout_devices and keep_device is None:
                await delete_all_sessions(session, user_id)
            elif logout_devices:
                others = (
                    await session.execute(
                        select(Device.device_id).where(
                            Device.user_id == user_id, Device.device_id != keep_device
                        )
                    )
                ).scalars()
                for device_id in list(others):
                    await self._delete_device_tokens(session, user_id, device_id)
                    await session.execute(
                        delete(Device).where(
                            Device.user_id == user_id, Device.device_id == device_id
                        )
                    )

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
