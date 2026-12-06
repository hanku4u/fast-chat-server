"""The database schema: identity, rooms, events and state, media, account data,
receipts, federation, agents and admin.

Migrations in ``storage/migrations/versions`` create it. Times are milliseconds
since the epoch (BIGINT), as in Matrix. Event JSON is stored as canonical-JSON
text so it can be re-served byte for byte.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Stable constraint names keep Alembic migrations (and SQLite batch mode) predictable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# BIGINT autoincrement primary keys need to be INTEGER in SQLite to alias the rowid.
BigIntPK = BigInteger().with_variant(Integer(), "sqlite")
ID = String(255)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# --- identity -------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(ID, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    avatar_url: Mapped[str | None] = mapped_column(Text)
    # None for people; "agent" for LLM agents; "appservice" for appservice users.
    user_type: Mapped[str | None] = mapped_column(String(32))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_deactivated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_ts: Mapped[int] = mapped_column(BigInteger)


class UserExternalId(Base):
    """Maps an identity provider subject (GitLab's immutable ``sub``) to a user."""

    __tablename__ = "user_external_ids"

    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject: Mapped[str] = mapped_column(String(255), primary_key=True)
    user_id: Mapped[str] = mapped_column(ID, ForeignKey("users.user_id"), index=True)


class UserPassword(Base):
    """A user's password hash (auth.password_login). Users without a row can't
    sign in with a password."""

    __tablename__ = "user_passwords"

    user_id: Mapped[str] = mapped_column(ID, ForeignKey("users.user_id"), primary_key=True)
    password_hash: Mapped[str] = mapped_column(Text)
    updated_ts: Mapped[int] = mapped_column(BigInteger)


class Device(Base):
    __tablename__ = "devices"

    user_id: Mapped[str] = mapped_column(ID, ForeignKey("users.user_id"), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    last_seen_ts: Mapped[int | None] = mapped_column(BigInteger)
    last_seen_ip: Mapped[str | None] = mapped_column(String(64))


class AccessToken(Base):
    __tablename__ = "access_tokens"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "device_id"],
            ["devices.user_id", "devices.device_id"],
            ondelete="CASCADE",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    # SHA-256 of the token; the token itself is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(ID, index=True)
    device_id: Mapped[str] = mapped_column(String(255))
    created_ts: Mapped[int] = mapped_column(BigInteger)
    expires_ts: Mapped[int | None] = mapped_column(BigInteger)
    refresh_token_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("refresh_tokens.id", ondelete="CASCADE")
    )


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "device_id"],
            ["devices.user_id", "devices.device_id"],
            ondelete="CASCADE",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(ID, index=True)
    device_id: Mapped[str] = mapped_column(String(255))
    created_ts: Mapped[int] = mapped_column(BigInteger)
    # Set once the token has been exchanged; reuse after that revokes the chain.
    next_token_id: Mapped[int | None] = mapped_column(BigInteger)


# --- rooms and events -------------------------------------------------------------


class Room(Base):
    __tablename__ = "rooms"

    room_id: Mapped[str] = mapped_column(ID, primary_key=True)
    room_version: Mapped[str] = mapped_column(String(32))
    creator: Mapped[str | None] = mapped_column(ID)
    created_ts: Mapped[int] = mapped_column(BigInteger)
    is_public: Mapped[bool] = mapped_column(Boolean, default=False)
    # State group holding the room's current (resolved) state. Null for rooms
    # created before state groups existed; filled in on first use.
    current_state_group: Mapped[int | None] = mapped_column(BigInteger)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_room_stream", "room_id", "stream_ordering"),
        Index("ix_events_room_depth", "room_id", "depth"),
    )

    event_id: Mapped[str] = mapped_column(ID, primary_key=True)
    room_id: Mapped[str] = mapped_column(ID, ForeignKey("rooms.room_id"))
    type: Mapped[str] = mapped_column(String(255))
    state_key: Mapped[str | None] = mapped_column(String(255))
    sender: Mapped[str] = mapped_column(ID)
    origin_server_ts: Mapped[int] = mapped_column(BigInteger)
    depth: Mapped[int] = mapped_column(BigInteger)
    # Position in the local "main" stream; drives /sync. Unique and gap-tolerant.
    # Backfilled events get negative positions from the "backfill" stream.
    stream_ordering: Mapped[int] = mapped_column(BigInteger, unique=True)
    json: Mapped[str] = mapped_column(Text)
    # Outliers are known events whose place in the room DAG we haven't processed.
    outlier: Mapped[bool] = mapped_column(Boolean, default=False)
    rejected_reason: Mapped[str | None] = mapped_column(Text)
    redacted_by: Mapped[str | None] = mapped_column(ID)
    # For state events: the state event this one replaced (clients get prev_content).
    replaces_state: Mapped[str | None] = mapped_column(ID)
    # The room state *before* this event (a state group). Null for outliers.
    state_group: Mapped[int | None] = mapped_column(BigInteger)
    # Accepted by its own state but not by the room's current state: stored,
    # never shown to clients and never a forward extremity.
    soft_failed: Mapped[bool] = mapped_column(Boolean, default=False)


class EventEdge(Base):
    __tablename__ = "event_edges"

    event_id: Mapped[str] = mapped_column(
        ID, ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True
    )
    prev_event_id: Mapped[str] = mapped_column(ID, primary_key=True, index=True)


class EventAuth(Base):
    __tablename__ = "event_auth"

    event_id: Mapped[str] = mapped_column(
        ID, ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True
    )
    auth_event_id: Mapped[str] = mapped_column(ID, primary_key=True)


class RoomForwardExtremity(Base):
    __tablename__ = "room_forward_extremities"

    room_id: Mapped[str] = mapped_column(ID, ForeignKey("rooms.room_id"), primary_key=True)
    event_id: Mapped[str] = mapped_column(ID, primary_key=True)


class CurrentStateEvent(Base):
    __tablename__ = "current_state_events"

    room_id: Mapped[str] = mapped_column(ID, ForeignKey("rooms.room_id"), primary_key=True)
    type: Mapped[str] = mapped_column(String(255), primary_key=True)
    state_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    event_id: Mapped[str] = mapped_column(ID)
    # Denormalised for membership queries ("which rooms is @u in?").
    membership: Mapped[str | None] = mapped_column(String(32))


class RoomMembership(Base):
    """Every membership event, for history and sync (current state is above)."""

    __tablename__ = "room_memberships"
    __table_args__ = (Index("ix_room_memberships_user_room", "user_id", "room_id"),)

    event_id: Mapped[str] = mapped_column(
        ID, ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(ID)
    room_id: Mapped[str] = mapped_column(ID, index=True)
    sender: Mapped[str] = mapped_column(ID)
    membership: Mapped[str] = mapped_column(String(32))


class EventTxnId(Base):
    """Client transaction IDs, for idempotent sends and ``unsigned.transaction_id``."""

    __tablename__ = "event_txn_ids"

    user_id: Mapped[str] = mapped_column(ID, primary_key=True)
    device_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    txn_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    event_id: Mapped[str] = mapped_column(
        ID, ForeignKey("events.event_id", ondelete="CASCADE"), index=True
    )
    created_ts: Mapped[int] = mapped_column(BigInteger)


class RoomAlias(Base):
    __tablename__ = "room_aliases"

    room_alias: Mapped[str] = mapped_column(ID, primary_key=True)
    room_id: Mapped[str] = mapped_column(ID, ForeignKey("rooms.room_id"), index=True)
    creator: Mapped[str] = mapped_column(ID)


class AccountData(Base):
    """Global (room_id = '') and per-room account data."""

    __tablename__ = "account_data"

    user_id: Mapped[str] = mapped_column(ID, primary_key=True)
    room_id: Mapped[str] = mapped_column(ID, primary_key=True)
    type: Mapped[str] = mapped_column(String(255), primary_key=True)
    content: Mapped[str] = mapped_column(Text)
    stream_id: Mapped[int] = mapped_column(BigInteger, index=True)


class Receipt(Base):
    __tablename__ = "receipts"

    room_id: Mapped[str] = mapped_column(ID, ForeignKey("rooms.room_id"), primary_key=True)
    receipt_type: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ID, primary_key=True)
    # '' for unthreaded receipts.
    thread_id: Mapped[str] = mapped_column(ID, primary_key=True)
    event_id: Mapped[str] = mapped_column(ID)
    ts: Mapped[int] = mapped_column(BigInteger)
    stream_id: Mapped[int] = mapped_column(BigInteger, index=True)


class Filter(Base):
    __tablename__ = "filters"

    user_id: Mapped[str] = mapped_column(ID, primary_key=True)
    filter_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    json: Mapped[str] = mapped_column(Text)


class Media(Base):
    __tablename__ = "media"

    media_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(255))
    upload_name: Mapped[str | None] = mapped_column(Text)
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[str] = mapped_column(ID, index=True)
    created_ts: Mapped[int] = mapped_column(BigInteger)
    quarantined: Mapped[bool] = mapped_column(Boolean, default=False)


class RemoteMedia(Base):
    """A copy of another server's media, fetched over federation for local users.

    Separate from ``media``: another server's media IDs may equal ours. The file's
    store key is ``remote/<origin>/<first two characters>/<media_id>``.
    """

    __tablename__ = "remote_media"

    origin: Mapped[str] = mapped_column(String(255), primary_key=True)
    media_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(255))
    upload_name: Mapped[str | None] = mapped_column(Text)
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    fetched_ts: Mapped[int] = mapped_column(BigInteger)
    # Updated at most hourly when the copy is served; copies unused for
    # media.remote_cache_days are removed.
    last_access_ts: Mapped[int] = mapped_column(BigInteger, index=True)
    quarantined: Mapped[bool] = mapped_column(Boolean, default=False)


# --- agents ---------------------------------------------------------------------


class ForgottenRoom(Base):
    """A room a user left and then forgot (``POST /rooms/{roomId}/forget``).

    It applies to the membership event the user forgot at: a later membership
    (a new invite or join) makes the room visible again.
    """

    __tablename__ = "forgotten_rooms"

    user_id: Mapped[str] = mapped_column(ID, primary_key=True)
    room_id: Mapped[str] = mapped_column(ID, primary_key=True)
    membership_event_id: Mapped[str] = mapped_column(ID)
    forgotten_ts: Mapped[int] = mapped_column(BigInteger)


class AgentRun(Base):
    """One agent invocation: who asked, what it cost, how it ended."""

    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_agent_created", "agent_user_id", "created_ts"),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    agent_user_id: Mapped[str] = mapped_column(ID)
    room_id: Mapped[str] = mapped_column(ID, index=True)
    trigger_event_id: Mapped[str] = mapped_column(ID)
    requester: Mapped[str] = mapped_column(ID)
    # running | done | awaiting_approval | error
    status: Mapped[str] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(255))
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    # Time spent running, excluding any wait for a human's approval.
    active_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Whose provider and key ran it: "server" (the agent's own model) or "user"
    # (the requester's, from user_llm_providers).
    paid_by: Mapped[str] = mapped_column(String(16), default="server", server_default="server")
    error: Mapped[str | None] = mapped_column(Text)
    created_ts: Mapped[int] = mapped_column(BigInteger)
    finished_ts: Mapped[int | None] = mapped_column(BigInteger)


class UserLlmProvider(Base):
    """The LLM provider a person set up for agents to use when they ask them
    (``agents.credentials = "user"``). The API key is encrypted with
    ``agents.credentials_key``, bound to the user ID."""

    __tablename__ = "user_llm_providers"

    user_id: Mapped[str] = mapped_column(ID, ForeignKey("users.user_id"), primary_key=True)
    # "openai" | "openai_compatible"
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(255))
    # None for "openai" (https://api.openai.com/v1).
    base_url: Mapped[str | None] = mapped_column(Text)
    # nonce + XChaCha20-Poly1305 ciphertext; None: the server needs no key.
    api_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    # The key's last four characters, to show which key is saved.
    api_key_hint: Mapped[str | None] = mapped_column(String(8))
    created_ts: Mapped[int] = mapped_column(BigInteger)
    updated_ts: Mapped[int] = mapped_column(BigInteger)


class UserConnection(Base):
    """A person's token for a company service (``agents.connections``), which agent
    tools use to act with their access. Encrypted with ``agents.credentials_key``,
    bound to the user ID and the service."""

    __tablename__ = "user_connections"

    user_id: Mapped[str] = mapped_column(ID, ForeignKey("users.user_id"), primary_key=True)
    # The service's id in agents.connections.
    service_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    # For services that use basic auth: the user name sent with the token.
    username: Mapped[str | None] = mapped_column(String(255))
    # nonce + XChaCha20-Poly1305 ciphertext.
    token_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    # The token's last four characters, to show which token is saved.
    token_hint: Mapped[str | None] = mapped_column(String(8))
    # Who the service says the token belongs to ("Connected as ...").
    account_name: Mapped[str | None] = mapped_column(String(255))
    # "ok", or "refused" once the service answered 401 to it: reconnect needed.
    status: Mapped[str] = mapped_column(String(16), default="ok")
    created_ts: Mapped[int] = mapped_column(BigInteger)
    updated_ts: Mapped[int] = mapped_column(BigInteger)


class AgentPendingApproval(Base):
    """A run paused on tools that need a human's approval. Survives restarts."""

    __tablename__ = "agent_pending_approvals"

    approval_event_id: Mapped[str] = mapped_column(ID, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_runs.run_id"))
    agent_user_id: Mapped[str] = mapped_column(ID)
    room_id: Mapped[str] = mapped_column(ID, index=True)
    requester: Mapped[str] = mapped_column(ID)
    trigger_event_id: Mapped[str] = mapped_column(ID)
    thread_root: Mapped[str | None] = mapped_column(ID)
    # pydantic-ai message history (ModelMessagesTypeAdapter JSON) and pending calls.
    messages_json: Mapped[str] = mapped_column(Text)
    calls_json: Mapped[str] = mapped_column(Text)
    created_ts: Mapped[int] = mapped_column(BigInteger)


# --- room state at events -----------------------------------------------------------


class StateGroup(Base):
    """A room state map, stored as a delta against ``prev_group`` (or in full when
    ``prev_group`` is null). Immutable once written; chains stay short because a
    full snapshot is written every ``SNAPSHOT_INTERVAL`` deltas."""

    __tablename__ = "state_groups"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    room_id: Mapped[str] = mapped_column(ID, index=True)
    prev_group: Mapped[int | None] = mapped_column(BigInteger)
    chain_length: Mapped[int] = mapped_column(Integer, default=0)
    # JSON: [[type, state_key, event_id or null], ...] (null removes the key)
    delta: Mapped[str] = mapped_column(Text)


# --- federation ---------------------------------------------------------------------


class FederationDestination(Base):
    """Outbound progress per remote server: which local events it has received."""

    __tablename__ = "federation_destinations"

    destination: Mapped[str] = mapped_column(String(255), primary_key=True)
    # Highest local stream position whose events were delivered (or skipped).
    last_stream: Mapped[int] = mapped_column(BigInteger, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    retry_after_ts: Mapped[int] = mapped_column(BigInteger, default=0)


class FederationInboundTxn(Base):
    """Transactions received from other servers, so retries get the same answer."""

    __tablename__ = "federation_inbound_txns"

    origin: Mapped[str] = mapped_column(String(255), primary_key=True)
    txn_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    response: Mapped[str] = mapped_column(Text)
    received_ts: Mapped[int] = mapped_column(BigInteger, index=True)


# --- streams and federation keys ----------------------------------------------------


class StreamPosition(Base):
    """Counters for sync streams (events, receipts, to-device, device lists, ...)."""

    __tablename__ = "stream_positions"

    stream_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    position: Mapped[int] = mapped_column(BigInteger, default=0)


class RemoteServerKey(Base):
    """Verify keys fetched from other servers (or a notary), with their validity."""

    __tablename__ = "remote_server_keys"

    server_name: Mapped[str] = mapped_column(String(255), primary_key=True)
    key_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    verify_key: Mapped[str] = mapped_column(String(64))
    valid_until_ts: Mapped[int] = mapped_column(BigInteger)
    # Set when the key is an "old_verify_key" (expired but still valid for old events).
    expired_ts: Mapped[int | None] = mapped_column(BigInteger)
    fetched_from: Mapped[str] = mapped_column(String(255))
    fetched_ts: Mapped[int] = mapped_column(BigInteger)


# --- administration ---------------------------------------------------------------


class BlockedRoom(Base):
    """Rooms an admin shut down: local users can't join or be invited to them."""

    __tablename__ = "blocked_rooms"

    room_id: Mapped[str] = mapped_column(ID, primary_key=True)
    blocked_by: Mapped[str] = mapped_column(ID)
    reason: Mapped[str | None] = mapped_column(Text)
    blocked_ts: Mapped[int] = mapped_column(BigInteger)


class AdminAuditEntry(Base):
    """Every change made through the admin API: who, what, when."""

    __tablename__ = "admin_audit"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    ts: Mapped[int] = mapped_column(BigInteger, index=True)
    admin: Mapped[str] = mapped_column(ID)
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(255), index=True)
    detail: Mapped[str] = mapped_column(Text)  # JSON
