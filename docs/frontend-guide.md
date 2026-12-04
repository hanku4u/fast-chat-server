# Frontend guide (Vue + matrix-js-sdk)

fast-chat-server ships no UI. Frontend teams build their own clients against the
standard [Matrix Client-Server API](https://spec.matrix.org/latest/client-server-api/)
with [`matrix-js-sdk`](https://github.com/matrix-org/matrix-js-sdk). Everything
below is covered by the end-to-end test in `tests/e2e/js/e2e.mjs`, which is the
best runnable reference.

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
FCS_AUTH__SSO_REDIRECT_ALLOWLIST='["http://localhost:5173/*"]' \
FCS_CORS__ALLOW_ORIGINS='["http://localhost:5173"]' \
uv run fcs run --port 8008
```

The mock GitLab signs you in as `alice`, `bob`, `admin` (all in group `eng`) or
`carol` (group `sales`, which is refused by default). There are no passwords.

## Login (GitLab SSO)

Login is a browser redirect flow. No passwords are handled by your app.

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
| Rooms | `createRoom` (presets, name, topic, alias, invites, initial state), `joinRoom` (ID or alias), `invite`, `kick`, `ban`, `unban`, `leave` |
| Messages | `sendEvent` / `sendTextMessage` (idempotent by transaction ID), `redactEvent`, `scrollback` / `/messages`, `/context`, `fetchRoomEvent` |
| State | `sendStateEvent`, `getStateEvent`, `/state`, `/members`, `/joined_members` |
| Sync | `/sync` long-polling with filters (timeline limit, room lists) |
| Ephemeral | typing (`sendTyping`), read receipts (`sendReadReceipt`), read markers |
| Users | profiles (`setDisplayName`, `setAvatarUrl`), user directory search, account data (global and per room) |
| Media | `uploadContent`; download with **authenticated** media (`mxcUrlToHttp(..., useAuthentication=true)` and an `Authorization` header) |
| Discovery | `/.well-known/matrix/client`, `/versions`, `/capabilities`, public room directory |

Not available yet: end-to-end encryption (disabled by policy; `m.room.encryption`
is rejected), federation with other department servers (Phase 2), push
notifications, threads aggregation, spaces, Sliding Sync. Presence always
reports `offline`.

### Media in `<img>` tags

Media downloads need the access token, so `<img src>` won't work directly. Fetch
with the header and use an object URL:

```ts
const url = client.mxcUrlToHttp(mxc, undefined, undefined, undefined, false, true, true)!;
const blob = await (await fetch(url, {
  headers: { Authorization: `Bearer ${client.getAccessToken()}` },
})).blob();
imgEl.src = URL.createObjectURL(blob);
```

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
| `GET /_fcs/v1/server` | server name, version, SSO and encryption settings |
| `GET /_fcs/v1/agents` | LLM agents on this server (when agents are enabled) |

With `FCS_ENABLE_DOCS=true`, each API part serves OpenAPI docs, e.g.
`<base_url>/_matrix/client/docs` and `<base_url>/_fcs/v1/docs`.

## Errors

Errors use the Matrix format `{"errcode": "M_FORBIDDEN", "error": "..."}`; the
SDK raises them as `MatrixError` with `.errcode`. Expired access tokens return
`M_UNKNOWN_TOKEN` with `soft_logout: true`: refresh with the refresh token
(the SDK does this automatically when created with `refreshToken`).
