# `core`: Matrix protocol logic

`src/fast_chat_server/core/` holds the parts of the Matrix specification that can
be written as pure functions: canonical JSON, base64, identifier grammar, ed25519
signing, content and reference hashes, the redaction algorithm, room version
definitions, the event authorization rules and state resolution v2, plus one
non-Matrix helper (SSO redirect URL matching). Nothing in
`core` does I/O: no HTTP, no SQL, no global state (see `core/__init__.py`). It
works on plain `dict` events and returns values or raises exceptions. The
`services` and `federation` packages load events from the database, call into
`core`, and store the results. This keeps the hard, spec-defined parts testable
in isolation, against spec vectors and reference libraries.

The layering rule (from `docs/PLAN.md`) is `api → services → (core, storage, bus)`.
`core` imports nothing from the rest of the package.

## Module map

| Module | Implements (Matrix spec) | Main names |
|---|---|---|
| `core/canonical_json.py` | Appendix "Canonical JSON" | `encode_canonical_json`, `CanonicalJSONError` |
| `core/encoding.py` | Unpadded base64 | `encode_base64`, `decode_base64` |
| `core/ids.py` | Appendix "Identifier Grammar" | `UserID`, `RoomID`, `RoomAlias`, `parse_server_name`, `is_valid_server_name`, `validate_event_id`, `normalize_localpart`, `random_string`, `InvalidIdError` |
| `core/signing.py` | Appendix "Signing JSON" | `SigningKey`, `VerifyKey`, `sign_json`, `verify_signed_json`, `load_or_create_signing_key`, `SignatureError` |
| `core/hashing.py` | "Signing events": content hash, reference hash, event IDs | `compute_content_hash`, `add_content_hash`, `check_content_hash`, `compute_reference_hash`, `compute_event_id`, `sign_event`, `hash_and_sign_event`, `HashMismatchError` |
| `core/redaction.py` | "Redactions" (per room version) | `redact_event` |
| `core/room_versions.py` | Room version feature flags | `RoomVersion`, `EventFormat`, `StateResAlgorithm`, `Stability`, `KNOWN_ROOM_VERSIONS`, `CREATABLE_ROOM_VERSIONS`, `DEFAULT_ROOM_VERSION`, `get_room_version`, `UnsupportedRoomVersionError` |
| `core/auth_rules.py` | Room versions → "Authorization rules" | `check_auth_rules`, `auth_types_for_event`, `get_user_power_level`, `get_named_level`, `get_send_level`, `AuthError` |
| `core/state_res.py` | State resolution v2 | `resolve_state`, `auth_chain`, `is_power_event`, `MissingEventError` |
| `core/redirects.py` | Not Matrix: SSO `redirectUrl` allowlist | `redirect_url_allowed`, `check_redirect_pattern` |

## Canonical JSON and encoding

`encode_canonical_json(value, *, strict=True)` returns UTF-8 bytes with keys
sorted, no whitespace and no unnecessary escapes (`json.dumps` with
`ensure_ascii=False`, `separators=(",", ":")`, `sort_keys=True`). Before encoding,
an iterative walk (no recursion, so deep input cannot exhaust the stack) rejects
non-JSON types, non-string keys, NaN and infinities. In strict mode it also
rejects floats and integers outside `[-(2**53)+1, 2**53-1]`.

Strict mode is the default. Everything about an event (hashing, signing, the
event ID, signature checks and the stored JSON) passes
`strict=version.strict_canonicaljson`, which is true for room versions 6 and
later, so events in versions 1–5 may carry floats and large integers.
Federation request signing and request bodies are never strict, because a
transaction can carry such events; for anything strict mode accepts the bytes
are the same.

`encode_base64(data, *, urlsafe=False)` produces unpadded base64.
`decode_base64` accepts both alphabets and padded or unpadded input, as the spec
asks.

## Identifiers (`core/ids.py`)

- `parse_server_name` splits `host[:port]`, validating DNS names, IPv6 literals in
  brackets and the port range. `is_valid_server_name` is the boolean form.
- `UserID.parse(value, strict=False)` accepts historical localparts (printable
  ASCII except `:`) by default, which is what remote servers may send.
  `strict=True` applies the rules for new local users (`[a-z0-9._=\-/+]`).
- `RoomID.parse` / `RoomID.generate(server_name)` (18 random alphanumerics) and
  `RoomAlias.parse`. All IDs are limited to 255 bytes.
- `validate_event_id` only checks the `$` sigil and length; it accepts both the
  v1/v2 form (`$opaque:server`) and the hash-based form.
- `normalize_localpart` maps an external username (GitLab) to a valid strict
  localpart by lowercasing and replacing other characters with `_`. Callers
  handle collisions.

## Signing (`core/signing.py`)

`SigningKey` wraps a PyNaCl ed25519 key with a version (key ID `ed25519:<version>`).
Key files use the one-line format shared with Synapse,
`ed25519 <version> <unpadded-base64 seed>`, via `SigningKey.to_line` /
`SigningKey.from_line`. `load_or_create_signing_key(path)` reads that file or
creates it with mode `0600`; it is used by `app.py` and the `fcs gen-key` command
in `cli.py`. Generated versions look like `a_XXXX`.

`sign_json(obj, server_name, key, *, strict=True)` returns a copy with
`signatures[server_name][key_id]` added. The signed bytes are the canonical JSON
of the object without `signatures` and `unsigned`; existing signatures are kept.
`verify_signed_json(obj, server_name, verify_key, *, strict=True)` raises
`SignatureError` when the signature is missing, malformed or wrong, or the object
can't be encoded. `VerifyKey.from_base64(key_id, public)`
builds a verify key from a key server response.

These functions are used for event signatures, federation request signing
(`federation/client.py`), and the server key response (`app.py`).

## Hashing and event IDs (`core/hashing.py`)

- `compute_content_hash(event, *, strict=True)` is SHA-256 over the event
  without `unsigned`, `signatures` and `hashes`. `add_content_hash(event,
  version)` writes it to `hashes.sha256`.
- `check_content_hash` raises `HashMismatchError` on a wrong or missing hash. Per
  the spec, a mismatch means the event is stored redacted, not rejected; this is
  done in `federation/keyring.py` (`verify_event`).
- `compute_reference_hash` is SHA-256 over the *redacted* event without
  `signatures`, `unsigned` and `age_ts`.
- `compute_event_id` derives the event ID from the reference hash:
  `$` + standard base64 for room version 3 (`EventFormat.V2`), URL-safe base64
  for 4 and later (`EventFormat.V3`). It raises `ValueError` for versions 1 and 2,
  whose event IDs are chosen by the origin server.
- `sign_event` signs the redacted form of the event and copies the signatures
  onto the full event. `hash_and_sign_event` adds the content hash first, then
  signs, in the order the spec requires.

Local events are built in `services/events.py` (`_persist`) with
`hash_and_sign_event` followed by `compute_event_id`. Incoming PDUs get their ID
recomputed in `federation/inbound.py` (`parse_pdu`); any `event_id` field sent by
the remote server is ignored. A PDU that is not valid canonical JSON for its
room version (a float in a v6+ room, for example) is a `PduError`.

## Redaction (`core/redaction.py`)

`redact_event(event, version)` returns a new dict (the input is not modified)
keeping only the allowed top-level keys and content keys. It is the input to the
reference hash and to event signing, and is used when serving redacted events
(`services/serialize.py`) and verifying signatures (`federation/keyring.py`).

Room-version differences handled:

| Rule | Versions |
|---|---|
| `origin`, `membership`, `prev_state` kept at top level | 1–10 |
| `m.room.create`: only `creator` kept; from v11 the whole content is kept | 1–10 / 11 |
| `m.room.join_rules`: `allow` kept | 8+ |
| `m.room.member`: `join_authorised_via_users_server` kept | 9+ |
| `m.room.member`: `third_party_invite.signed` kept | 11 |
| `m.room.power_levels`: `invite` kept | 11 |
| `m.room.aliases`: `aliases` kept | 1–5 |
| `m.room.redaction`: `redacts` kept in content | 11 |

`m.room.history_visibility` keeps `history_visibility` in all versions. A
`third_party_invite` object without `signed` becomes `{}` in v11, matching
Synapse so reference hashes agree.

Redaction *application* (deciding whether a redaction event takes effect, and
recording `events.redacted_by`) is not in `core`: see `_apply_redaction` and
`redaction_allowed` in `services/events.py`.

## Room versions (`core/room_versions.py`)

`RoomVersion` is a frozen dataclass of its `identifier`, a `stability`
(`Stability`, always `STABLE` and not read anywhere) and feature flags:
`event_format`, `state_res`, `enforce_key_validity`, `strict_canonicaljson`, `special_case_aliases`, `knock`,
`restricted_join_rule`, `join_authorised_via_redaction`, `knock_restricted`,
`integer_power_levels`, `v11_redaction_rules`, `implicit_room_creator` and
`redacts_in_content`. `_version(identifier, number)` derives the flags from the
version number. `get_room_version(identifier)` raises
`UnsupportedRoomVersionError` for unknown identifiers.

| Set | Versions | Where it is enforced |
|---|---|---|
| `KNOWN_ROOM_VERSIONS` | 1–11 | hashing, redaction, auth rules |
| `CREATABLE_ROOM_VERSIONS` | 10, 11 | `services/rooms.py` (room creation), `settings.py` (`default_room_version` must be one of these) |
| `DEFAULT_ROOM_VERSION` | 11 | default of the `default_room_version` setting |
| `FEDERATION_ROOM_VERSIONS` (in `federation/membership.py`) | 3–11 | `make_join` `ver` list, the version in `make_join`/`make_leave` responses, incoming invites |

`GET /capabilities` (`api/client/misc.py`) reports every known version, marking
the creatable ones `stable` and the rest `unstable`. Versions 1 and 2 cannot be
joined over federation because they use server-assigned event IDs.

## Authorization rules (`core/auth_rules.py`)

`check_auth_rules(event, auth_state, version)` raises `AuthError` unless the event
passes the rules. `auth_state` maps `(type, state_key)` to event dicts and must
contain the events chosen by `auth_types_for_event` that exist in the room. The
module docstring states the scope: room versions 3–11, including restricted and
knock joins, and the `m.room.aliases` rule of versions 1–5.

Order of checks, following the spec:

1. `m.room.create`: no `prev_events`, room ID domain matches the sender's, a
   known `room_version`, and a `creator` before v11.
2. A create event must be in `auth_state`; `m.federate: false` blocks senders from
   other servers.
   Room versions 1–5 (`special_case_aliases`): `m.room.aliases` is allowed when
   its state key is the sender's server name and refused otherwise (also when
   it has no state key), with no membership or power level check.
3. `m.room.member`: `_check_membership` handles `join` (creator's first join,
   bans, `invite`/`knock`/`public`/`restricted`/`knock_restricted` join rules),
   `invite`, `leave` (including kick and unban), `ban` and `knock`.
4. The sender must be joined.
5. `m.room.third_party_invite` is rejected.
6. The sender's power level must reach the level required for the event type.
7. State keys starting with `@` must equal the sender.
8. `m.room.power_levels`: `_check_power_levels` validates the new content and the
   change rules (no raising above your own level, no changing users at or above
   your level).

Helpers used elsewhere:

- `auth_types_for_event(event, version)` implements "auth events selection":
  create, power levels, the sender's member event, plus the target's member
  event, join rules and the authorising user's member event for membership
  events.
- `get_user_power_level`, `get_named_level` (`ban`, `kick`, `redact`, `invite`)
  and `get_send_level` apply the spec defaults when there is no power levels
  event (creator 100, others 0; `invite` 0, others 50). `_as_int` accepts
  numeric strings before v10 and only integers from v10 (`integer_power_levels`).
  The creator is the create event's `sender` from v11 (`implicit_room_creator`)
  and `content.creator` before.

### How the rest of the code uses it

| Caller | Use |
|---|---|
| `services/events.py` `prepare_event` | Builds `auth_events` with `auth_types_for_event` from current state, then `check_auth_rules` against current state; `AuthError` becomes HTTP 403. `create_room_event` checks the create event against `{}`. |
| `federation/inbound.py` `_auth_reason` | For an incoming PDU: all auth events must be known and not rejected, no duplicates, no types outside `auth_types_for_event`; then `check_auth_rules` against the event's own auth events and against the resolved state before it (failure stores it with `rejected_reason`). A second check against the room's current state sets `soft_failed`. |
| `federation/inbound.py` `store_outliers` | Outliers (auth chains, join state) are checked against their own auth events only. |
| `federation/backfill.py` `_store_one` | Backfilled events are checked against their own auth events only. |
| `services/rooms.py`, `agents/runtime.py` | `get_user_power_level` / `get_named_level` for permission decisions (for example tool approvals). |
| `services/events.py` `redaction_allowed`, `client_may_redact` | `get_user_power_level` vs the `redact` level (see "Redactions" in `events-and-state.md`). |

## State resolution v2 (`core/state_res.py`)

`resolve_state(state_sets, event_map, version, rejected=frozenset())` merges
several state maps (`{(type, state_key): event_id}`) into one. The caller passes
an `event_map` (`{event_id: event dict}`, `auth_events` as lists of IDs) that
contains every event in the state sets and their full auth chains, and the set of
rejected event IDs. Rejected events never enter the result and are never used as
auth events. A required event that is missing raises `MissingEventError` (a
`LookupError`).

Steps, as in the spec:

1. Split into unconflicted and conflicted state. One state set (or none) is
   returned unchanged.
2. Full conflicted set = conflicted events plus the auth difference (events in
   some but not all of the auth chains of the state sets), minus rejected and
   unknown events.
3. Power events (`is_power_event`: create, power levels, join rules, and
   kicks/bans) plus their auth ancestors in the full conflicted set are sorted by
   `_reverse_topological_power_sort` (Kahn's algorithm; ties go to higher sender
   power, then earlier `origin_server_ts`, then smaller event ID).
4. `_iterative_auth_checks` applies them on top of the unconflicted state; events
   that fail auth are skipped. Unconflicted state is re-applied.
5. The remaining events are ordered by `_mainline_order` (position relative to the
   resolved power levels mainline, then timestamp, then ID), checked
   iteratively, and unconflicted state is applied again.

`auth_chain(event_ids, event_map)` returns the transitive auth events (not the
inputs themselves); a missing ancestor ends that branch.

### How the rest of the code uses it

- `services/state.py` `StateStore.resolve` deduplicates the state sets, loads the
  events and their auth chains from the database (`StateStore.event_map`, which
  also collects rejected IDs) and calls `resolve_state`.
- `federation/inbound.py` resolves the state after each `prev_event` into the
  state before an incoming event.
- `services/events.py` `persist_federated` resolves the state after every
  forward extremity into the room's new current state.
- `auth_chain` serves the federation `/state`, `/state_ids` and `/event_auth`
  endpoints (`api/federation/server.py`) and `send_join` responses
  (`federation/membership.py`).

Rooms are assumed to be small (one department), so whole auth chains are loaded
into memory for each resolution.

## SSO redirect allowlist (`core/redirects.py`)

Not part of the Matrix spec, but pure, so it lives here.
`check_redirect_pattern(pattern)` raises `ValueError` for an allowlist entry that
is not an absolute `http`/`https` URL, has a wildcard in its scheme or host, or
contains backslashes, whitespace or control characters; `settings.py` runs it
on `auth.sso_redirect_allowlist`. `redirect_url_allowed(url, patterns)` requires
the same scheme, host (case-insensitive) and port as a pattern, with no user
info, and matches the rest of the URL with `fnmatch`. `services/sso.py` uses it
to check `redirectUrl`.

## Changing `core` safely

- Keep it pure. Anything that needs the database or the network belongs in
  `services` or `federation`, which then calls `core` with loaded data.
- Room-version behaviour should hang off a `RoomVersion` flag, not a version
  number comparison in the calling code. Adding a version means adding its flags
  in `room_versions.py`, then checking redaction, hashing, auth rules and state
  resolution against the spec for that version.
- Making a version creatable means adding it to `CREATABLE_ROOM_VERSIONS`; that
  also makes it valid for the `default_room_version` setting.
- Changes to `canonical_json`, `signing`, `hashing` or `redaction` change event
  IDs and signatures. Run the spec-vector and reference-library tests below.
- Changes to `auth_rules` affect local sends, federation acceptance, soft failure
  and state resolution at the same time.

## Not implemented / known limitations

- State resolution v1 (room version 1). `StateResAlgorithm.V1` exists as a flag
  only; nothing reads `RoomVersion.state_res`. Rooms of versions 1 and 2 are not
  federated, and only 10 and 11 can be created.
- Room versions 12 and later are unknown.
- Third-party invites (`m.room.third_party_invite` events and
  `third_party_invite` in membership content) are always rejected.
- `check_auth_rules` does not check the shape of `auth_events` (duplicates,
  unexpected types, rejected auth events). `federation/inbound.py` does that.
- Signatures on `join_authorised_via_users_server` joins are checked in
  `federation/keyring.py`, not in the auth rules.
- `RoomVersion.enforce_key_validity` is defined but not read anywhere.
  `federation/keyring.py` checks key validity against `origin_server_ts` for all
  versions.
- `docs/PLAN.md` lists `core/events.py` (pydantic PDU models) and
  `core/power_levels.py`; neither exists. Events are plain dicts, and power level
  helpers live in `auth_rules.py`.

## Tests

All under `tests/unit/core/`:

| File | Covers |
|---|---|
| `test_signing_spec_vectors.py` | The spec's signing examples (spec key, empty object, simple object, minimal event), two Synapse event vectors, and the spec's canonical JSON examples. |
| `test_core_misc.py` | Strict canonical JSON, base64, key file round trip, signature tampering, event ID format per version, content hash vs reference hash, server names, user and room IDs, `normalize_localpart`, room version table. Includes differential tests against the matrix.org reference libraries: 2000 random values encoded with `canonicaljson.encode_canonical_json` and 200 random objects signed with `signedjson.sign.sign_json` and verified with `signedjson.sign.verify_signed_json`. |
| `test_redaction.py` | Top-level and content rules per version, v11 changes, input not mutated. |
| `test_auth_rules.py` | Create, joins (creator, invite-only, public, restricted), invites, leave/kick/ban, power levels, knock, third-party invites, auth event selection. |
| `test_old_room_versions.py` | Room versions 1–5: floats and large integers hash, sign and verify non-strictly; the same in v6+ is a `PduError` / `SignatureError`; malformed PDUs (`parse_pdu`); the `m.room.aliases` auth rule. |
| `test_redirects.py` | SSO redirect patterns and URLs that must be allowed or refused. |
| `test_state_res.py` | The classic state resolution v2 scenarios used by Synapse and the spec (ban vs power levels, join-rule evasion, off-topic power levels, topic resets, mainline sort), built from small DAGs and resolved event by event. |

`signedjson` and `canonicaljson` are development dependencies (`pyproject.toml`),
not runtime ones. There are no Hypothesis property tests for state resolution
yet, although `docs/PLAN.md` plans them. End-to-end behaviour of state
resolution across servers is covered by `tests/integration/test_federation.py`.
