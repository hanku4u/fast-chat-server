# Roadmap

What fast-chat-server does not do yet, what it does only partly, and what to
build next. Phases 0 to 3 of the [plan](PLAN.md) are done, and so are the first
Phase 4 items (backfill, the admin API, metrics and tracing). This page is the
list that remains.

Items are grouped by priority. Each says what is missing today, where in the
code it lives, and roughly what done looks like.

## Known bugs

The bugs found while writing these docs (#17 to #48) are fixed, each with a
regression test. New bugs get a GitHub issue labelled `bug` and a failing test
first.

## Priority 1: before a real department relies on it

These are about safety and confidence rather than features. A pilot with
friendly users can run without them; a production rollout should not.

### Client rate limiting

**Today:** nothing limits how often a client can send messages, create rooms,
upload media, log in or join. Only agents are rate limited (per agent and room,
in `agents/runtime.py`), and failed password logins lock a user name for a
while (`auth.login_attempts_per_window`, in `services/auth.py`). Media has a
size limit and an optional per-user quota, but no rate limit. One buggy
frontend loop can fill the database and fan out to every federated server.

**Done looks like:** per-user and per-IP token buckets for the expensive
endpoints (send, createRoom, join, invite, upload, login), `M_LIMIT_EXCEEDED`
with `retry_after_ms`, settings for the rates, admins exempt. Buckets live on
the bus cache so they hold across workers.

### GitLab group membership re-checked after login

**Today:** `allowed_groups` and `admin_groups` are checked only when a user signs
in through GitLab (`services/sso.py`). A user removed from the GitLab group keeps
access until their tokens expire or they are logged out; with refresh tokens
that can be indefinitely. `is_admin` is stored at login the same way.

**Done looks like:** re-check groups on refresh (using GitLab's API with a
stored or service token) or on a schedule, deactivate or log out users who lost
access, update `is_admin`. This is part of the "GitLab user lifecycle sync" item
in the plan.

### Trial against a real GitLab

**Today:** SSO is tested only against the mock provider in
`testing/mock_oidc.py`, which implements what the code expects. Claim names
(`groups_direct`), scopes, token lifetimes and error responses from a real
GitLab have not been exercised.

**Done looks like:** a documented trial with a GitLab test application, fixes
for whatever differs, and the steps added to [authentication.md](authentication.md).

### Interoperability and conformance testing

**Today:** federation is tested only between two fast-chat-server instances in
process. Nothing checks it against Synapse or another homeserver, and
Complement does not run.

**Done looks like:**
- a Complement image (`Dockerfile.complement`) and a CI job running a curated
  allowlist of tests, grown over time;
- one manual or scripted federation test with a Synapse instance (join, send,
  invite, leave, backfill both ways);
- property tests for state resolution (order independence) as the plan proposes.

### Load test

**Today:** no load test has been run. Known costs: state resolution on every
inbound PDU with several forward extremities, `/sync` building responses per
user, SQLite's single writer.

**Done looks like:** a repeatable load script (for example Locust) for a
department-sized workload: a few hundred users, long-polling sync, a message
rate typical for chat, one federated peer. Record latency percentiles and the
database/CPU profile; fix the worst hotspot; document sizing guidance.

### Security review

**Today:** no independent review. Areas that deserve one: the SSO flow
(state, redirect allowlist, login tokens), token storage and refresh rotation,
X-Matrix request authentication and key fetching, event authorisation and soft
failure, media upload handling, the admin API, and the metrics endpoint.

**Done looks like:** a review against the Matrix spec's security notes and
OWASP ASVS basics, issues fixed, and dependency scanning (for example
`pip-audit`) in CI.

## Priority 2: correctness and completeness gaps

### History visibility

**Today:** every room behaves as `history_visibility: shared`
(`services/sync.py`). Members see the whole history, including events from
before they were invited, whatever the room's setting says. Users who left see
history up to their leave.

**Done looks like:** `joined`, `invited`, `shared` and `world_readable` enforced
in `/sync`, `/messages`, `/context`, `/event`, and on the federation endpoints
that return events (`/backfill`, `/event`, `/get_missing_events`), using the
state at each event.

### Gaps in the middle of the timeline

**Today:** backfill (`federation/backfill.py`) fills history backwards from the
oldest event we hold, and stops once it reaches the room's create event. If a
partition healed through `/state_ids` (the inbound PDU path gives up on fetching
a long run of missing events), the events in that hole are never fetched, and
`/messages` jumps over them silently.

**Done looks like:** record gaps when an event is accepted with unknown
`prev_events`, return a pagination token at the gap, and backfill from it when
a client paginates there.

### Backfilled events checked against auth events only

**Today:** backfilled events are checked for signatures and hashes and
authorised against their own auth events, but the state before each event is
not computed, and they never soft-fail.

**Done looks like:** compute the state before a backfilled event when its
`prev_events` are known (as inbound PDUs do) and apply the same checks.

### Multiple workers

**Today:** the database and bus are shared, but some things are per process:
- typing notifications (`services/ephemeral.py`), so users on another worker
  don't see them; the typing serial is part of the sync token, so a token from
  one worker means something else on another;
- the federation sender (`federation/outbound.py`): PDU progress is durable, but
  every worker starts a sender for every destination with its own transaction
  counter, so events can be sent twice; EDUs are in memory; an admin "retry"
  wakes only the worker that handled the request;
- agent job ordering and the concurrency limit (`agents/runtime.py`);
- the backfill "nothing found" retry timer.

`fcs run` starts a single uvicorn process (it has no `--workers` option):
several workers currently mean several processes started by whatever runs the
host application.

**Done looks like:** typing on the bus; one federation sender per server
elected with a database or Redis lock; agent dispatch through a shared queue or
a single elected worker; a tested multi-process deployment in CI.

### Server discovery and keys

**Today:** discovery uses static routes from `federation.servers`, then
`/.well-known/matrix/server`, then the server name on port 8448
(`federation/client.py`). There are no SRV lookups and no notary
servers: keys are fetched only from the server itself (`federation/keyring.py`).
New rooms use version 10 or 11 (`CREATABLE_ROOM_VERSIONS`). Rooms on other
servers can be joined, and invites accepted, for versions 3 to 11
(`FEDERATION_ROOM_VERSIONS` in `federation/membership.py`), not 1 and 2.

**Done looks like:** `_matrix-fed._tcp` SRV lookups, optional notary key
fetching (`/_matrix/key/v2/query`) for keys of servers that are offline,
Room versions 1 and 2 can probably stay unsupported. (Retired keys are
published with `old_verify_keys`; see the rotation steps in `configuration.md`.)

### Federation hardening

**Today:** federation is limited by an allowlist (`federation.mode`), but there
is no per-server rate limiting of inbound requests, no limit on concurrent
inbound transactions per origin, and no mutual TLS option.

**Done looks like:** per-origin request limits and transaction concurrency,
optional mTLS between department servers for networks that require it.

## Priority 3: features

### Connections to company services (agents acting as the person who asks)

**Today:** done (steps 1 to 3 below;
see [agents.md](agents.md#connections-to-company-services)): the settings, the
account API, `ctx.deps.connection()`, the gate and notices, approvals by the
requester, and the admin API, and in the web client a Connections section in
the profile, Connect buttons, requester-only approval cards and the admin view.
The demo has a Tracker agent that works with Jira this way, and
[`examples/company_tools`](../examples/company_tools) has GitLab, Jira and
Confluence tools to copy, with a [guide for tool authors](company-tools.md) and
a [getting-started stage](getting-started.md#7-agents-that-use-your-companys-tools).

**Done looks like:** people connect their own accounts on company services
(self-hosted GitLab, Jira, Confluence, or any service that takes a token), and
agent tools act with the asker's access. The package provides the plumbing, not
the tools: developers write the tools they need.

- **Configuration:** the admin lists the services (`id`, `kind` as a preset for
  GitLab, Jira or Confluence, `base_url`, optional `ca_bundle`; other services
  set how the token is sent and where it's checked). People never enter
  addresses.
- **People connect in their profile** by pasting a personal access token. The
  server checks it against the service ("Connected as …"), stores it encrypted
  with `agents.credentials_key`, and never returns it.
- **Tools** call `await ctx.deps.connection("jira")` for an HTTP client already
  pointed at the service with the asker's token, never the token itself.
  Agents declare what they need (`MatrixAgent(connections=["jira"])`); people
  without it get a notice with a button to connect, as for AI providers. A token
  the service refuses (401) is marked for reconnecting, and the person is told.
- **Approvals:** on agents that use connections, only the person whose token
  would be used can approve a tool call.
- **Admins** see who connected what (never tokens) and can remove connections;
  deactivation removes them.

Plan, one PR each against main:

1. ~~Server side: settings, encrypted storage, the account API, token checks,
   `ctx.deps.connection()`, the `connections=[...]` gate and notices, refused
   tokens, approvals by the token's owner, admin view and removal.~~ Done.
2. ~~Web client: a Connections section in the profile, the gate and Connect
   buttons, the admin view.~~ Done.
3. ~~Docs and an example: a tool author's guide with example GitLab, Jira and
   Confluence tools, a getting-started stage, notes for corporate networks
   (internal certificates, `NO_PROXY`, token expiry).~~ Done.

Later, if asked for: Atlassian Cloud specifics, OAuth "Connect" buttons.

### Agent artifacts (a document panel next to the chat)

**Today:** agents' answers are formatted: their Markdown is sent as HTML
(`formatted_body`) and the web client shows it sanitized, with tables and code
(step 1 below), and tools send files people download from the chat with
`ctx.deps.send_file(...)` (step 2). Agents write documents (artifacts) with
versions, and work from the latest one, a person's edit included
(`MatrixAgent(artifacts=True)`, `ctx.deps.send_artifact(...)`; step 3). The web
client shows them as cards that open in a panel beside the chat: rendered
Markdown, CSV tables, plain text, versions and a download (step 4). People
edit them one at a time and save new versions, warned when one was saved
meanwhile; agents don't update a document someone is editing (step 5).

**Done looks like:** agents create documents (markdown, plain text, CSV) that
open in a panel beside the chat, rendered (markdown, tables, code) and
downloadable. One person at a time can edit one and save it as a new version;
the agent works from the latest version when asked about it.

- An artifact is an agent message with the document as an `m.file` attachment
  plus an `fcs.artifact` field (`id`, `kind`, `title`, `version`), so downloads
  and federation work like any file, and other clients show an attachment.
- Rendering is sanitized (LLM output must never run in the browser).

Plan, one PR each against main:

1. ~~Markdown in chat messages (agents send formatted text; the client renders
   sanitized markdown and tables).~~ Done.
2. ~~Agents send files (`room.send_file(...)`).~~ Done.
3. ~~Artifacts on the server: the event format, versions,
   `room.send_artifact(...)`, the latest version in the agent's context.~~ Done.
4. ~~The artifact panel: split view, rendering, CSV tables, download.~~ Done.
5. ~~Editing: edit, save as a new version, a warning when it changed meanwhile.~~ Done.

Later, if asked for: editing CSV as a table, comparing versions, documents
listed in the room header, and editing sessions the server enforces.

### Push notifications

**Today:** push rules endpoints are stubs (`api/client/misc.py` returns an empty
rule set), `GET /pushers` returns none, and `/sync` always reports zero unread
notifications.

**Done looks like:** the default push rules evaluated on new events,
notification counts in `/sync`, pushers and a push gateway client.

### Thumbnails

**Today:** the thumbnail endpoint returns the original file (`api/media.py`).

**Done looks like:** scaled and cropped thumbnails generated with Pillow (an
optional extra), cached next to the original, with dimension and type limits.

### Presence

**Today:** presence is always `offline`; `PUT .../presence` is accepted and
ignored, and `/sync` returns no presence events.

**Done looks like:** online/unavailable/offline tracked from sync activity on
the bus, sent in `/sync` and as `m.presence` EDUs, with a setting to turn it off.

### GitLab user lifecycle

**Today:** users are created at first login and never updated from GitLab
except at the next login.

**Done looks like:** a periodic sync with the GitLab API that deactivates
blocked or deleted users, updates display names, and optionally maps GitLab
groups to room membership.

### Retention, export and legal hold

**Today:** nothing expires; there is no export.

**Done looks like:** per-server and per-room retention (`m.room.retention`)
with a purge job, admin export of a room's history or a user's data, and a
legal hold flag that suspends purging. Confirm requirements with compliance
first (open question 3 in the plan).

### Lazy-loading members in `/sync`

**Today:** `/messages` already returns only the member events of the senders in
the chunk, but `/sync` ignores the filter's `lazy_load_members` and sends the
full room state on an initial sync. Fine for department-sized rooms, costly for
large ones.

**Done looks like:** `lazy_load_members` honoured in `/sync`.

### Room upgrades

**Today:** `POST /rooms/{roomId}/upgrade` is not implemented.

**Done looks like:** the upgrade endpoint with tombstones, copying state and
power levels, and inviting members.

### Admin API follow-ups

- Purge room history and delete rooms entirely (shutdown currently blocks the
  room and removes local members, but keeps its events).
- Edit a user's display name and avatar from the API.
- Reports (`POST /rooms/{roomId}/report/{eventId}`) and a review queue.

## Deferred unless a frontend team needs it

These were ruled out of scope in the plan's decisions log, not forgotten:

- **End-to-end encryption** (keys upload/query/claim, device lists, to-device
  messages, cross-signing, key backup) and E2EE-capable agents. Rooms are
  unencrypted by design.
- **Simplified Sliding Sync** (MSC4186), needed for Element X. The supported
  clients use `/sync` v3 through matrix-js-sdk.
- **Guest access, third-party invites, identity servers, application
  services.**

## Housekeeping

- Keep `docs/PLAN.md` as the historical design record; track new work here.
- When an item is done, remove it from this page and update the module page
  and the README's "Known limitations".
