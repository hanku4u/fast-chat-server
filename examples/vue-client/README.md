# Example web client (Vue 3 + matrix-js-sdk)

A web client for fast-chat-server that exercises what the server implements. The
quickest way to see it is the [demo](../demo), which serves this client with two
federating servers and scripted agents.

## Features

- **Sign-in** with GitLab SSO, using refresh tokens (legacy `/v3/refresh`;
  matrix-js-sdk only refreshes OAuth 2 tokens itself). Sign out of this device or
  everywhere. When the server has `auth.password_login` on, sign in with a user
  name and password, and sign up when `auth.registration` is `open`. When the
  server has `auth.dev_login` on (local development), "Continue as a temporary
  user" signs in as a new user with a random name.
- **Rooms:** create (public or private, with invites), explore and join from the
  room directory, accept or decline invites, direct chats, leave.
- **Messages:**
  - Text with `@mention` autocomplete (`m.mentions`), `/me`, replies, threads, edits (↑ edits your last message), deletion, reactions.
  - Formatted messages (`formatted_body`, such as agents' Markdown answers: headings, lists, tables, code, links), sanitized with DOMPurify.
  - Image and file uploads (button, paste or drop), and downloads; files' captions are shown with them.
  - Documents (artifacts, `fcs.artifact`) that agents write show as cards. A card opens the document in a panel beside the chat: Markdown rendered (sanitized, no raw HTML or images) or as source, plain text, CSV as a table. The panel has the document's versions (it follows the latest; older ones show a notice) and a download. Drag its left edge to resize it (or focus the edge and use the arrow keys; double-click resets); the width is remembered.
  - Editing documents, one person at a time: **Edit** the latest version (its text and title) and **Save** it as the next version. Others see who is editing and can't start; if a version is saved while you edit, you're warned before saving over it. Leaving with unsaved changes asks first.
  - Failed sends can be retried or discarded.
- **Live state:** typing notices, read receipts, unread counts, back-pagination
  (including history from before you joined a room on another server).
- **Room header:** Invite people, show the member list, and room settings, one click each.
- **Member list:** members grouped by role (admins, moderators, members, agents), with a
  menu on each (right-click or ⋯): message, copy ID, change role, remove, ban. Pending
  invites and bans, with cancel and unban.
- **Invite dialog:** pick several people (users on other servers by Matrix ID) and agents,
  then invite them together.
- **Room settings:** overview (icon, name, topic, address, servers), privacy (invite only
  or anyone on the server, the room directory), roles (who may send, invite, delete
  others' messages, remove, ban, change settings), and a danger zone (leave; delete for
  server admins, which uses the admin shutdown).
- **Spaces** (Matrix's spaces, like Discord servers): a rail on the far left with Home
  (direct messages and rooms in no space) and each space you're in, with unread
  counts. Picking a space shows its rooms in its order; rooms you haven't joined are
  dimmed, and clicking one joins it. Create a space (with a first room), invite people
  to it, create rooms in it (by default its members can join them without an invite),
  add rooms you already have, reorder or remove them, and browse them all on the
  space's home page. Space settings have the same tabs as a room's, plus Rooms.
- **Room menu** on each room in the sidebar (right-click or ⋯): mark as read, invite,
  settings, copy the address, leave, delete.
- **Themes:** dark, light, or follow the system (the default; dark unless the system prefers light). Switch from the button
  next to your name, or under Appearance in your profile.
- **Agents** (`GET /_fcs/v1/agents`):
  - An *Agents* list for starting direct chats.
  - Agent badges and model names on messages.
  - Approval cards for tools that need a human decision; they approve or deny by reacting on the request.
  - Agents that run on your own AI provider (`credentials: "user"` in the catalogue): until you set one up, a
    direct chat with one shows a "Set up AI provider" banner instead of the message box, group rooms with one
    show a dismissible hint, and the agent's "needs_provider" notice gets a button.
  - Agents that work with company services as you (`connections` in the catalogue): the same, with a
    "Connect Jira" (or GitLab, ...) button that opens the Connections section of your profile at that
    service. On their approval cards (`approval_by: "requester"`) only the person who asked can approve,
    since the tool acts as them; others with the power level can still deny.
- **Profile:** display name, avatar, theme, password and your devices, and an *AI provider* section
  (`/_fcs/v1/account/llm`): OpenAI or a self-hosted OpenAI-compatible server the admin allowed, your API key
  (shown only by its last four characters once saved), a model picked from the provider's list, and what
  agents used on it in the last 30 days. A *Connections* section (`/_fcs/v1/account/connections`) lists
  the company services the server offers: paste a personal access token, see who the service says you are
  ("Connected as …") and the token's last four characters, check it again, replace it or disconnect.
- **Server admin** (`/_fcs/admin/v1`, shown to server admins):
  - An overview, plus users, rooms, media, federation destinations and the audit log.
  - Actions on each: create a password user, set a user's password, make them an admin or not,
    deactivate or reactivate them, sign them out, shut down or unblock a room, quarantine or delete
    media (local, and cached remote media, whose cache can be purged), retry federation, remove a
    user's AI provider key or connections. The overview counts who connected each service.
- **Phones:** under 48rem the layout becomes a single column with the spaces as a strip
  across the top. The room list is a drawer (☰ in the room header); the member list, thread
  and document panels are full-screen sheets; a tap on a message shows its actions; dialogs
  are bottom sheets; form fields are 16px so iOS doesn't zoom; and the composer clears the
  home indicator.

## Develop

```bash
npm ci
VITE_HOMESERVER_URL=http://localhost:8008 npm run dev   # http://localhost:5173
```

The repository's `docker compose up` stack is set up for this: it allows
`http://localhost:5173` as an SSO redirect and CORS origin. For another server,
add the dev server's URL (for example `http://localhost:5173/*`) to
`auth.sso_redirect_allowlist` and its origin to `cors.allow_origins`.

Without `VITE_HOMESERVER_URL`, the client asks its own origin for `config.json`
(the demo host and `fcs run` serve it). Failing that, it assumes the server is
mounted at `<origin>/chat`.

`npm run build:package` builds the client into `src/fast_chat_server/web`, where
the release workflow puts it so that `fcs run` serves it at `/`.

## Layout

| Path | |
|---|---|
| `src/lib/session.ts` | Login, token refresh, the `MatrixClient`, and a `tick` that turns SDK events into Vue reactivity |
| `src/lib/timeline.ts` | Turns room events into view models. Reactions, edits, threads, replies and approval outcomes are aggregated here, because the server doesn't aggregate relations. |
| `src/lib/html.ts` | Sanitizing the HTML of formatted messages (DOMPurify): which tags, attributes and links are kept |
| `src/lib/media.ts` | Uploads, and authenticated downloads shown through `blob:` URLs |
| `src/lib/artifacts.ts` | Documents: their text, Markdown rendering (markdown-it without raw HTML, then sanitized), CSV parsing, who is editing (`fcs.artifact.editing`), saving a version |
| `src/lib/fcs.ts` | The `/_fcs/v1` and `/_fcs/admin/v1` APIs |
| `src/lib/store.ts` | App state: the open room, panels, dialogs, agents, toasts; shared room actions (leave, delete, mark as read) |
| `src/lib/theme.ts` | The theme choice, applied as `data-theme` on `<html>` |
| `src/lib/spaces.ts` | Spaces: the selected space, its rooms in order, the hierarchy, and creating, adding, moving and removing rooms |
| `src/style.css` | Theme tokens (colours for dark and light) and base styles. Components use only these variables |
| `src/components/` | The views. `admin/` holds the admin console. |

The `MatrixClient` lives outside Vue's reactive state. Computeds call `track()`
to re-run when the SDK reports a change; [`docs/frontend-guide.md`](../../docs/frontend-guide.md)
explains this and other details.

## Browser tests

```bash
npm run build
npx playwright install chromium   # once
npm run test:browser
```

`tests/run.mjs` (with `tests/harness.mjs`) starts the mock GitLab on :19000 and
two demo servers from this checkout, `eng.localhost` on :18008 and
`sales.localhost` on :18009, using SQLite in a temporary directory and
federating with each other. It runs them with `uv run`, so it needs `uv` and
the Python extras (`uv sync --all-extras`). It then drives the client
in Chromium:

- `tests/single-server.mjs`: rooms, invites, typing, reactions, replies, edits, threads, an image, deletion, a helpdesk DM with tool approval, a Markdown table, a CSV the agent sends (downloaded), documents in the panel (rendering, source, download, versions, sanitizing, a CSV table), sanitizing of formatted messages (scripts, handlers, images, `javascript:` links), an agent in a group room, spaces, the temporary-user sign-in, password sign-up and sign-in, and the admin console.
- `tests/federation.mjs`: an invite across servers, history from before the join, messages and reactions both ways, an agent on one server answering a user on the other, and the federation admin page.
- `tests/ai-provider.mjs`: the Writer agent on eng runs on each person's own AI provider. Bob can't message it until he sets up a provider (a fake OpenAI-compatible server the harness runs), then it answers on his model and key; Alice, without one, gets the notice in a group room; the admin sees Bob's provider (without the key) and removes it.
- `tests/documents.mjs`: resizing the document panel, and editing a document. Alice edits while Bob sees she is and can't start; her save is version 2, which Bob's panel follows. Bob edits while a version 3 arrives: he's warned and saves anyway (version 4, renamed). Cancelling unsaved changes asks first.
- `tests/connections.mjs`: the Tracker agent on eng works with a fake Jira the harness runs. Bob can't message it until he connects Jira (a wrong token is refused first); then it reads his issues with his token, and comments as him once he approves. In a group room Alice, who hasn't connected, gets the hint and the notice's button, and can't approve what Tracker does as Bob; the admin sees Bob's connection (without the token) and removes it.
- `tests/mobile.mjs`: the same client at a phone's size (390×844, touch): the room list is closed until its button opens it and closes it again on a pick or the scrim; creating a room works from the drawer; nothing overflows sideways in the room, a thread, the member list or the admin console; a tap shows a message's actions; panel headers and the composer stay on screen; the composer doesn't trigger iOS zoom.

A scenario fails on any page error or unexpected HTTP error. Failures leave
screenshots and server logs in `test-results/`; `SCREENSHOTS=1` saves a
screenshot at each step as well. The ports can be changed with
`FCS_TEST_OIDC_PORT`, `FCS_TEST_ENG_PORT`, `FCS_TEST_SALES_PORT` and
`FCS_TEST_LLM_PORT` (the fake LLM server) and `FCS_TEST_JIRA_PORT` (the fake Jira).
