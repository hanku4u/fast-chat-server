"""Configuration. Build it in code (``Settings(...)``) or from ``FCS_*`` environment variables.

Nested fields use ``__`` in environment variables, e.g. ``FCS_FEDERATION__MODE=open``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from fast_chat_server.core.ids import InvalidIdError, parse_server_name
from fast_chat_server.core.room_versions import CREATABLE_ROOM_VERSIONS, DEFAULT_ROOM_VERSION

# Spec versions advertised on /_matrix/client/versions. matrix-js-sdk refuses to talk
# to servers that don't advertise a recent enough version; Phase 1 fills in what
# these promise.
DEFAULT_SPEC_VERSIONS = [f"v1.{n}" for n in range(1, 13)]


class FederationSettings(BaseModel):
    mode: Literal["allowlist", "open", "disabled"] = "allowlist"
    allowlist: list[str] = Field(default_factory=list)
    # Value for /.well-known/matrix/server ("m.server"). Defaults to <server_name>:443.
    public_host: str | None = None
    # Static routes, server name → base URL (e.g. {"sales.corp.example":
    # "https://matrix.sales.corp.example:8448"}). Skips discovery for those servers.
    servers: dict[str, str] = Field(default_factory=dict)
    # Seconds between retries to an unreachable server start at this and double.
    retry_initial_seconds: float = 5.0
    retry_max_seconds: float = 3600.0

    @field_validator("allowlist")
    @classmethod
    def _valid_names(cls, names: list[str]) -> list[str]:
        for name in names:
            parse_server_name(name)
        return names

    def allows(self, server_name: str) -> bool:
        if self.mode == "disabled":
            return False
        return self.mode == "open" or server_name in self.allowlist


class CorsSettings(BaseModel):
    allow_origins: list[str] = Field(default_factory=lambda: ["*"])


class GitLabSettings(BaseModel):
    issuer: str | None = None
    client_id: str | None = None
    client_secret: SecretStr | None = None
    client_secret_file: Path | None = None
    # Access groups (D6): only members may log in. Empty means anyone in GitLab.
    allowed_groups: list[str] = Field(default_factory=list)
    admin_groups: list[str] = Field(default_factory=list)
    # Use the userinfo endpoint to include inherited (subgroup) memberships (D7).
    include_inherited_groups: bool = False


class AuthSettings(BaseModel):
    provider: Literal["gitlab"] = "gitlab"
    gitlab: GitLabSettings = Field(default_factory=GitLabSettings)
    sso_redirect_allowlist: list[str] = Field(default_factory=list)
    access_token_lifetime_seconds: int = 3600


class MediaSettings(BaseModel):
    store_path: Path = Path("media_store")
    max_upload_bytes: int = 50 * 1024 * 1024
    # Spec v1.11 deprecates unauthenticated /_matrix/media/v3/download; off by default.
    allow_unauthenticated_download: bool = False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FCS_", env_nested_delimiter="__", extra="ignore", frozen=True
    )

    server_name: str
    # Base URL clients use, including any mount prefix, e.g. https://eng.corp.example/chat
    public_baseurl: str | None = None

    database_url: str = "sqlite+aiosqlite:///./fcs.db"
    database_echo: bool = False
    auto_migrate: bool = True
    redis_url: str | None = None

    # Either a key line ("ed25519 <version> <seed>") or a path. The file is created
    # if missing. If neither is set, an ephemeral key is generated (dev only).
    signing_key: SecretStr | None = None
    signing_key_path: Path | None = None
    key_validity_period_ms: int = 24 * 60 * 60 * 1000

    default_room_version: str = DEFAULT_ROOM_VERSION
    encryption: Literal["disabled", "allowed"] = "disabled"

    federation: FederationSettings = Field(default_factory=FederationSettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    media: MediaSettings = Field(default_factory=MediaSettings)

    spec_versions: list[str] = Field(default_factory=lambda: list(DEFAULT_SPEC_VERSIONS))
    enable_docs: bool = False

    @field_validator("server_name")
    @classmethod
    def _valid_server_name(cls, value: str) -> str:
        try:
            parse_server_name(value)
        except InvalidIdError as exc:
            raise ValueError(str(exc)) from None
        return value

    @field_validator("public_baseurl")
    @classmethod
    def _strip_slash(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else value

    @model_validator(mode="after")
    def _check_room_version(self) -> Settings:
        if self.default_room_version not in CREATABLE_ROOM_VERSIONS:
            raise ValueError(
                f"default_room_version must be one of {sorted(CREATABLE_ROOM_VERSIONS)}"
            )
        return self

    @property
    def federation_public_host(self) -> str:
        if self.federation.public_host:
            return self.federation.public_host
        host, port = parse_server_name(self.server_name)
        return f"{host}:{port or 443}"
