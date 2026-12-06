"""Configuration. Build it in code (``Settings(...)``) or from ``FCS_*`` environment variables.

Nested fields use ``__`` in environment variables, e.g. ``FCS_FEDERATION__MODE=open``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from fast_chat_server.core.ids import InvalidIdError, parse_server_name
from fast_chat_server.core.redirects import check_redirect_pattern
from fast_chat_server.core.room_versions import CREATABLE_ROOM_VERSIONS, DEFAULT_ROOM_VERSION

# Spec versions advertised on /_matrix/client/versions. matrix-js-sdk refuses to talk
# to servers that don't advertise a recent enough version; Phase 1 fills in what
# these promise.
DEFAULT_SPEC_VERSIONS = [f"v1.{n}" for n in range(1, 13)]


class OldVerifyKey(BaseModel):
    """A signing key this server used before, published in ``old_verify_keys``."""

    key: str  # the public key, unpadded base64
    expired_ts: int  # when the server stopped signing with it, in ms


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
    # Absolute http(s) URLs; fnmatch wildcards only after the host, e.g.
    # "https://ui.example/*" (see core/redirects.py).
    sso_redirect_allowlist: list[str] = Field(default_factory=list)
    access_token_lifetime_seconds: int = 3600
    # Access tokens issued without a refresh token expire after this long (then the
    # client signs in again, and GitLab groups are checked again). None: never.
    non_refreshable_token_lifetime_seconds: int | None = 7 * 24 * 3600
    # For local development only: anyone who can reach the server may sign in as a
    # new temporary user with a random name, with no credentials (POST /register
    # with m.login.dummy). Never enable this on a shared or public server.
    dev_login: bool = False
    # Sign in with a user name and password (m.login.password). Works alongside
    # GitLab SSO, or on its own.
    password_login: bool = False
    # Who can create password accounts: "admin" (only admins, with `fcs user add`
    # or the admin API) or "open" (anyone, from the login page / POST /register).
    registration: Literal["admin", "open"] = "admin"
    password_min_length: int = Field(default=8, ge=1, le=1024)
    # Failed password attempts per user name before it's locked for a while.
    login_attempts_per_window: int = Field(default=10, ge=1)
    login_attempt_window_seconds: int = Field(default=15 * 60, ge=1)

    @field_validator("sso_redirect_allowlist")
    @classmethod
    def _valid_redirect_patterns(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            check_redirect_pattern(pattern)
        return patterns


class S3Settings(BaseModel):
    """``media.backend = "s3"``: AWS S3 or an S3-compatible store (Ceph RGW, MinIO...)."""

    bucket: str | None = None
    # Prepended to every object key, e.g. "fcs/" to share a bucket.
    prefix: str = ""
    region: str | None = None
    # For S3-compatible stores, e.g. "https://rgw.example.com". None: AWS.
    endpoint_url: str | None = None
    # Path-style URLs (endpoint/bucket/key); Ceph RGW and MinIO usually need this.
    force_path_style: bool = False
    # Leave both unset to use the standard AWS credential chain (environment
    # variables AWS_ACCESS_KEY_ID/..., shared config files, IAM roles).
    access_key_id: str | None = None
    secret_access_key: SecretStr | None = None
    connect_timeout_seconds: float = Field(default=10.0, gt=0)
    read_timeout_seconds: float = Field(default=60.0, gt=0)
    # Answer client downloads with a redirect to a short-lived presigned URL
    # instead of sending the file through the server. Off by default: the bucket
    # then needs CORS for the web client, and the server's own security headers
    # (Content-Security-Policy sandbox) are not on the response.
    redirect_downloads: bool = False
    redirect_expiry_seconds: int = Field(default=300, ge=1, le=7 * 24 * 3600)

    @field_validator("prefix")
    @classmethod
    def _prefix(cls, prefix: str) -> str:
        if prefix.startswith("/"):
            raise ValueError("media.s3.prefix must not start with /")
        return prefix


class MediaSettings(BaseModel):
    # Where files are stored. "local": under store_path on this machine.
    # "s3": in media.s3.bucket (needs the s3 extra).
    backend: Literal["local", "s3"] = "local"
    store_path: Path = Path("media_store")
    s3: S3Settings = Field(default_factory=S3Settings)
    max_upload_bytes: int = 50 * 1024 * 1024
    # Total bytes one user may have uploaded (None: no limit).
    max_bytes_per_user: int | None = None
    # Spec v1.11 deprecates unauthenticated /_matrix/media/v3/download; off by default.
    allow_unauthenticated_download: bool = False
    # Fetch other servers' media over federation when local users ask for it, and
    # keep a copy. Only servers that federation settings allow are asked.
    remote_fetch: bool = True
    # Largest remote file to fetch (None: max_upload_bytes).
    remote_max_bytes: int | None = Field(default=None, ge=1)
    # Give up on a remote fetch after this long, start to finish.
    remote_timeout_seconds: float = Field(default=60.0, gt=0)
    # After a failed fetch, answer with the same error for this long before trying again.
    remote_retry_seconds: float = Field(default=30.0, ge=0)
    # Copies of other servers' media that nobody has viewed for this many days are
    # removed (they are fetched again if needed). 0: keep them forever.
    # Quarantined copies are never removed, so they stay blocked.
    remote_cache_days: float = Field(default=30.0, ge=0)

    @property
    def remote_limit(self) -> int:
        return self.remote_max_bytes or self.max_upload_bytes

    @model_validator(mode="after")
    def _s3_needs_bucket(self) -> MediaSettings:
        if self.backend == "s3" and not self.s3.bucket:
            raise ValueError("media.backend is s3: set media.s3.bucket (FCS_MEDIA__S3__BUCKET)")
        return self


class MetricsSettings(BaseModel):
    """Prometheus metrics (needs ``fast-chat-server[metrics]``)."""

    enabled: bool = False
    # Served on the host app's root. Keep it off the public internet (reverse
    # proxy rule), or require a token: scrapers send ``Authorization: Bearer``.
    path: str = "/_fcs/metrics"
    bearer_token: SecretStr | None = None


class TracingSettings(BaseModel):
    """OpenTelemetry tracing (needs ``fast-chat-server[tracing]``)."""

    enabled: bool = False
    # global: use the host's tracer provider (set up by the host app or by
    # opentelemetry-instrument). otlp/console: the server sets up its own; OTLP
    # reads the standard OTEL_EXPORTER_OTLP_* environment variables.
    exporter: Literal["global", "otlp", "console"] = "global"
    service_name: str = "fast-chat-server"
    sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    # Put prompts and model replies on agent spans. Off: chats stay out of traces.
    agent_content: bool = False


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
    # Keys this server signed with before a rotation, by key ID ("ed25519:<version>"),
    # so other servers can still verify the events signed with them. `fcs
    # retire-key` prints an entry for a key file.
    old_verify_keys: dict[str, OldVerifyKey] = Field(default_factory=dict)

    default_room_version: str = DEFAULT_ROOM_VERSION
    encryption: Literal["disabled", "allowed"] = "disabled"

    federation: FederationSettings = Field(default_factory=FederationSettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    media: MediaSettings = Field(default_factory=MediaSettings)
    metrics: MetricsSettings = Field(default_factory=MetricsSettings)
    tracing: TracingSettings = Field(default_factory=TracingSettings)

    spec_versions: list[str] = Field(default_factory=lambda: list(DEFAULT_SPEC_VERSIONS))
    enable_docs: bool = False
    # The standalone server (`fcs run`) serves the bundled web client at /. Not used
    # when the server is mounted into another app with install().
    web_client: bool = True
    # The name the web client shows (title, login page); default: server_name.
    web_client_brand: str | None = None

    @field_validator("server_name")
    @classmethod
    def _valid_server_name(cls, value: str) -> str:
        try:
            parse_server_name(value)
        except InvalidIdError as exc:
            raise ValueError(str(exc)) from None
        return value

    @field_validator("old_verify_keys")
    @classmethod
    def _valid_old_keys(cls, keys: dict[str, OldVerifyKey]) -> dict[str, OldVerifyKey]:
        from fast_chat_server.core.signing import SignatureError, VerifyKey

        for key_id, old in keys.items():
            try:
                VerifyKey.from_base64(key_id, old.key)
            except SignatureError as exc:
                raise ValueError(f"old_verify_keys: {exc}") from None
        return keys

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
