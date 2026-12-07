# Frontend guide (Vue + matrix-js-sdk)

Released packages bundle the example web client (`fcs run` serves it at `/`),
but nothing ties you to it: frontend teams can build their own clients against the
standard [Matrix Client-Server API](https://spec.matrix.org/latest/client-server-api/)
with [`matrix-js-sdk`](https://github.com/matrix-org/matrix-js-sdk). Two runnable
references cover everything below. The end-to-end test in `tests/e2e/js/e2e.mjs`
is the shortest. The example client in [`examples/vue-client`](../examples/vue-client)
is a complete Vue app; [`examples/demo`](../examples/demo) runs it against two
federating servers.

## Local setup

```bash
docker compose up --build      # homeserver :8008, mock GitLab :9000, Postgres, Dragonfly
```

Or without Docker (SQLite, in-memory bus):

```bash
uv sync --all-extras
uv run fcs mock-oidc --port 9000 &
FCS_SERVER_NAME=localhost FCS_PUBLIC_BASEURL=http://localhost:8008 \
FCS_AUTH__GITLAB__ISSUER=http://localhost:9000 FCS_AUTH__GITLAB__CLIENT_ID=fcs \
FCS_AUTH__GITLAB__CLIENT_SECRET=secret \
FCS_AUTH__GITLAB__ALLOWED_GROUPS='["eng"]' \
FCS_AUTH__GITLAB__ADMIN_GROUPS='["eng/chat-admins"]' \
FCS_AUTH__SSO_REDIRECT_ALLOWLIST='["http://localhost:5173/*"]' \
FCS_CORS__ALLOW_ORIGINS='["http://localhost:5173"]' \
uv run fcs run --port 8008
```

The mock GitLab signs you in as `alice`, `bob`, `admin` (all in group `eng`) or
`carol` (group `sales`, refused by `allowed_groups=["eng"]` above and in the
Compose stack). `admin` is also in `eng/chat-admins`, so it is a server admin.
There are no passwords.

## Login (GitLab SSO)

With GitLab, login is a browser redirect flow: your app handles no passwords.
(Servers with `auth.password_login` on also accept `m.login.password`, and
`POST /register` when `auth.registration` is `open`; `GET /_fcs/v1/server` says
which. Repeated failed passwords for a user name get 429 `M_LIMIT_EXCEEDED`.)

```ts
import * as sdk from "matrix-js-sdk";

const baseUrl = "http://localhost:8008"; // or read /.well-known/matrix/client
const callback = `${window.location.origin}/login/callback`;

// 1. Send the browser to GitLab (via the homeserver).
export function startLogin() {
  const anon = sdk.createClient({ baseUrl });
  window.location.href = anon.getSsoLoginUrl(callback, "sso", "gitlab");
}

// 2. On /login/callback, exchange the one-time loginToken for an access token.
export async function finishLogin(): Promise<sdk.MatrixClient> {
  const loginToken = new URL(window.location.href).searchParams.get("loginToken");
  const anon = sdk.createClient({ baseUrl });
  const login = await anon.loginRequest({
    type: "m.login.token",
    token: loginToken!,
    refresh_token: true,
    initial_device_display_name: "Team Dashboard",
  });
  // Persist login.access_token / refresh_token / user_id / device_id (e.g. sessionStorage).
  return sdk.createClient({
    baseUrl,
    accessToken: login.access_token,
    refreshToken: login.refresh_token,
    userId: login.user_id,
    deviceId: login.device_id,
  });
}
```

Your callback URL must match an entry in the server's
`auth.sso_redirect_allowlist` (wildcards allowed, e.g. `https://ui.corp.example/*`),
and your origin must be in `cors.allow_origins`. Ask the server's operators to
add both. The `loginToken` is single-use and expires after 2 minutes.

Access to a department server is controlled by GitLab groups: only members of
the server's access groups (or their subgroups) can log in.

## Sync and rooms

```ts
const client = await finishLogin();
client.on(sdk.RoomEvent.Timeline, (event, room, toStartOfTimeline) => {
  if (toStartOfTimeline || event.getType() !== "m.room.message") return;
  console.log(room?.name, event.getSender(), event.getContent().body);
});
await client.startClient({ initialSyncLimit: 20 });

const { room_id } = await client.createRoom({
  name: "Release planning",
  preset: "private_chat",          // or "public_chat"
  invite: ["@bob:eng.corp.example"],
});
await client.sendTextMessage(room_id, "Hello!");
```

In Vue, keep the `MatrixClient` outside reactive state (e.g. a module-level
singleton or `markRaw(client)`) and copy what you render into refs from the
SDK's events; making the client itself reactive is slow and breaks the SDK.

### What's supported

| Area | Endpoints / SDK calls |
|---|---|
| Rooms | `createRoom` (presets, name, topic, alias, invites, initial state), `joinRoom` (ID or alias), `invite`, `kick`, `ban`, `unban`, `leave`, `forget` (after leaving) |
| Messages | `sendEvent` / `sendTextMessage` (idempotent by transaction ID), `redactEvent`, `scrollback` / `/messages`, `/context`, `fetchRoomEvent` |
| State | `sendStateEvent` (not for `m.room.member`: use the membership calls), `getStateEvent`, `/state`, `/members`, `/joined_members` |
| Sync | `/sync` long-polling with filters (timeline limit, room lists) |
| Ephemeral | typing (`sendTyping`), read receipts (`sendReadReceipt`), read markers |
| Users | profiles (`setDisplayName`, `setAvatarUrl`), user directory search, account data (global and per room) |
| Devices | `getDevices`, `setDeviceDetails`, `deleteDevice` (no user-interactive auth), `logout`, `logout/all` |
| Password | `setPassword` (`/account/password`, with the current password; only with `auth.password_login`) |
| Media | `uploadContent` (limit from `getMediaConfig()`, optionally a per-user quota; both give 413 `M_TOO_LARGE`); download with **authenticated** media (`mxcUrlToHttp(..., useAuthentication=true)` and an `Authorization` header) |
| Spaces | `createRoom` with `creation_content: {type: "m.space"}`, `m.space.child` / `m.space.parent` state, the `restricted` join rule, `getRoomHierarchy` |
| Directory | `getRoomIdForAlias`, `createAlias`, `deleteAlias`, `publicRooms` (with `generic_search_term`), `setRoomDirectoryVisibility` (needs the power level for `m.room.canonical_alias`, 50 by default) |
| Discovery | `/.well-known/matrix/client`, `/versions`, `/capabilities` |

Rooms can include users from other department servers: invite them by full
Matrix ID (`@carol:sales.corp.example`). The user directory lists only local
users, and only once they have signed in.

Not available yet: end-to-end encryption (disabled by policy; `m.room.encryption`
is rejected), push notifications, server-side relation aggregation (`/relations`,
`/threads`, bundled edits and reactions), the hierarchy of spaces on other
servers (federated `/hierarchy`), Sliding Sync, server-side
search (`/search`), room upgrades, knocking, thumbnails (the thumbnail endpoint
returns the original file) and URL previews. Presence always reports
`offline`. `publicRooms` returns one page (`limit`), with no `next_batch`.

### Media in `<img>` tags

Media downloads need the access token, so `<img src>` won't work directly. Fetch
with the header and use an object URL:

```ts
// Build the URL from the base URL yourself: mxcUrlToHttp() resolves an absolute
// path against it and so drops a path prefix such as /chat.
const [, server, mediaId] = /^mxc:\/\/([^/]+)\/([^/?#]+)$/.exec(mxc)!;
const url = `${client.baseUrl}/_matrix/client/v1/media/download/${server}/${mediaId}`;
const blob = await (await fetch(url, {
  headers: { Authorization: `Bearer ${client.getAccessToken()}` },
})).blob();
imgEl.src = URL.createObjectURL(blob);
```

### Client-side work

The example client does these itself; see `examples/vue-client/src/lib`.

- **Token refresh.** matrix-js-sdk refreshes only OAuth 2 tokens by itself. With
  SSO login and `refresh_token: true`, call `POST /_matrix/client/v3/refresh`
  before `expires_in_ms` runs out, then `client.setAccessToken()` (`session.ts`).
- **Relations.** The server stores reactions, edits (`m.replace`), replies and
  threads (`m.thread`) as ordinary events and doesn't aggregate them. Build
  reaction counts, the latest edit and thread summaries from the timeline
  (`timeline.ts`). Start the client with `threadSupport: false`, so the SDK
  doesn't call `/threads` or `/relations`.
- **Unread counts.** Notification counts in `/sync` are always 0. Count
  messages after your read receipt instead (`room.getEventReadUpTo(userId)`).
- **Unsent messages.** Pass `pendingEventOrdering: "detached"` to `startClient` to
  get `room.getPendingEvents()`, so failed sends can be shown and retried.
  A sent message's status stays `sent` until its remote echo arrives.
- **No VoIP.** Create the client with `disableVoip: true`: there is no TURN
  endpoint.
- **Formatted messages.** Messages with `format: "org.matrix.custom.html"` carry
  HTML in `formatted_body`: agents send their Markdown answers this way, and
  clients such as Element send people's. It comes from the network: **sanitize
  it** before inserting it (the example uses DOMPurify with the tags the Matrix
  spec suggests, http(s) and mailto links only, no images or styles; `html.ts`),
  drop `<mx-reply>` fallbacks with their content, and fall back to `body`.
- **Vue reactivity.** Keep the client out of reactive state. Bump a counter
  `ref` on SDK events (once per animation frame), and read it in the computeds
  that read SDK state (`track()` in `session.ts`).

## Custom events for your app

Matrix rooms carry any JSON event type, so team-specific features don't need
backend changes. Use your own namespace:

```ts
// A timeline event (appears in history, can be redacted)
await client.sendEvent(roomId, "com.corp.helpdesk.ticket", { ticket: 42, status: "open" });
// Room state (one current value per type + state_key)
await client.sendStateEvent(roomId, "com.corp.board", { columns: ["todo", "done"] }, "main");
```

Conventions: `com.corp.<team>.<thing>` for type names, at most 64 KiB per event,
and only the power level rules decide who may send what (by default anyone can
send timeline events; state needs power level 50).

## fast-chat-server extensions (`/_fcs/v1`)

Mounted next to the client API (`<base_url>/_fcs/v1`):

| Endpoint | Purpose |
|---|---|
| `GET /_fcs/v1/server` | server name, version, client base URL, federation mode, SSO and encryption settings, which sign-in methods are on (`password_login`, `registration`, `dev_login`), `password_min_length`, default room version |
| `GET /_fcs/v1/account` | the signed-in user (`user_id`, `admin`) and how they sign in: `has_password`, `identity_providers` |
| `GET /_fcs/v1/agents` | LLM agents on this server (when agents are enabled); `credentials: "user"` marks agents that run on the caller's own AI provider, and `provider_configured` says whether the caller has one |
| `GET/PUT/DELETE /_fcs/v1/account/llm`, `POST .../models` | The caller's own AI provider for those agents; see [`agents.md`](agents.md#account-api) |
| `GET /_fcs/v1/account/connections`, `PUT/DELETE .../{service}` | The caller's connections to company services (GitLab, Jira, ...) that agents use to act as them. In the agent catalogue, `connections` lists the services an agent needs (with `connected`), and `approval_by: "requester"` means only the person who asked can approve its tool calls; see [`agents.md`](agents.md#connections-to-company-services) |
| `/_fcs/admin/v1/...` | Server administration, for users in the server's admin groups; see [`admin.md`](admin.md) |

With `FCS_ENABLE_DOCS=true`, each API part serves OpenAPI docs, e.g.
`<base_url>/_matrix/client/docs` and `<base_url>/_fcs/v1/docs`.

## Errors

Errors use the Matrix format `{"errcode": "M_FORBIDDEN", "error": "..."}`; the
SDK raises them as `MatrixError` with `.errcode`. Expired access tokens return
`M_UNKNOWN_TOKEN`. If the token came with a refresh token, `soft_logout` is
`true`: refresh (see *Token refresh* above). Otherwise it is `false`: sign in
again. Tokens without a refresh token last 7 days by default. Malformed
parameters (a non-integer `limit` or `timeout`, an unknown receipt type) are
400 `M_INVALID_PARAM`; permission problems are 403 `M_FORBIDDEN`.
