# Demo: two departments, the web client and agents

`server.py` is a small FastAPI host app. It mounts fast-chat-server with
`MatrixServer.install()`, adds demo agents (Helpdesk and Echo, plus Writer and
Tracker when configured; see below) and serves the
[example web client](../vue-client) from the same origin. The agents run on
scripted Pydantic AI models, so the demo needs no LLM API key.

## Two federating servers (Docker)

```bash
docker compose -f examples/demo/docker-compose.yml up --build
```

| | URL | Sign in as |
|---|---|---|
| `eng.localhost` | http://localhost:8008 | `alice`, `bob`, or `admin` (server admin) |
| `sales.localhost` | http://localhost:8009 | `carol` (server admin on sales) |
| mock GitLab | http://localhost:9000 | (no passwords: pick a user) |

The two servers share Postgres (one database each), Dragonfly (one database
number each) and the mock GitLab, and reach each other through static routes
(`FCS_FEDERATION__SERVERS`). Each browser tab keeps its session in the origin's
local storage, so use a private window or another browser profile for a second
user on the same server.

The image sets `FCS_SIGNING_KEY_PATH=/data/signing.key` and
`FCS_MEDIA__STORE_PATH=/data/media`; each server keeps them in its own volume
(`eng-data`, `sales-data`).

Behind a TLS-inspecting proxy, build the image first with the proxy's CA as a
build secret (see the [Dockerfile](../../Dockerfile)) and then run
`up --no-build`.

## One server, without Docker

```bash
uv sync --all-extras
(cd examples/vue-client && npm ci && npm run build)
uv run fcs mock-oidc --port 9000 &
FCS_SERVER_NAME=localhost FCS_PUBLIC_BASEURL=http://localhost:8008/chat \
FCS_AUTH__GITLAB__ISSUER=http://localhost:9000 FCS_AUTH__GITLAB__CLIENT_ID=fcs \
FCS_AUTH__GITLAB__CLIENT_SECRET=secret \
FCS_AUTH__GITLAB__ADMIN_GROUPS='["eng/chat-admins"]' \
FCS_AUTH__SSO_REDIRECT_ALLOWLIST='["http://localhost:8008/*"]' \
uv run python examples/demo/server.py
```

Then open http://localhost:8008. The data goes to `fcs.db` and `media_store/`
in the current directory unless `FCS_DATABASE_URL` and `FCS_MEDIA__STORE_PATH`
say otherwise. Without `FCS_SIGNING_KEY_PATH` the server generates a new
signing key at every start (and logs a warning); that is fine for one server
on its own.

## Things to try

1. **Rooms and messages.** As alice, create a room and invite bob (sign in as bob
   once first: the user directory lists only people who have signed in). Then try
   reactions, replies, threads, ↑ to edit your last message, deleting, typing
   notices, read receipts and image uploads.
2. **Agents.** Click **Helpdesk** under *Agents* for a direct chat:
   - "what time is it?" (a tool call)
   - "who is in this room?" (a tool that reads the room)
   - "open a ticket: printer on floor 3 is jammed": this tool needs approval. Approve or deny it on the card, which reacts ✅ or ❌ on the request.
   - "list tickets" (answered in Markdown, shown as a table)
   - "export tickets" (sends a CSV file to download)
   - "write a ticket report" (a Markdown document: click its card to open it beside the chat)

   In a group room, add an agent from *Room details* and @mention it, or start a message with `!help`. It answers in a thread. **Echo** repeats what you say.

   **Writer** runs on each person's own AI provider. It is there when the server
   has `FCS_AGENTS__CREDENTIALS_KEY` (`openssl rand -base64 32`). Each person
   picks OpenAI or an allowed self-hosted server (`FCS_AGENTS__ALLOWED_BASE_URLS`,
   e.g. `'["http://localhost:11434/v1"]'` for Ollama) under *AI provider* in their
   profile. Until they do, Writer asks them to set one up. Writer puts drafts in
   documents (`artifacts=True`).

   **Tracker** works with Jira as the person who asks. It is there when the
   server also lists a `jira` service, e.g.
   `FCS_AGENTS__CONNECTIONS='[{"id": "jira", "kind": "jira", "base_url": "https://jira.corp.example"}]'`.
   Each person connects their Jira account under *Connections* in their profile
   by pasting a personal access token; then "show my issues" reads theirs, and
   "comment on OPS-7: deploying now" comments as them once they approve it.
3. **Federation** (Docker setup). As alice on eng, create a room and invite
   `@carol:sales.localhost`. As carol on sales, accept: the history from before
   she joined loads from eng. Carol can add sales' own Helpdesk, which then
   answers alice too.
4. **Administration.** Sign in as admin (eng) or carol (sales) and open
   **Server admin**. It shows server statistics, users (deactivate, reactivate,
   sign out, make admin), rooms (shut down, unblock), media (quarantine, delete;
   local and cached remote), federation destinations (with retry) and the audit
   log.

## Configuration

`server.py` reads the usual `FCS_*` settings (see
[`docs/configuration.md`](../../docs/configuration.md)), plus:

| Variable | Default | |
|---|---|---|
| `DEMO_WEB_DIR` | `examples/vue-client/dist` (`/app/web` in the image) | The built client, served at `/` |
| `DEMO_BRAND` | the server name | Name shown in the client's sidebar |
| `DEMO_MODEL` | (scripted) | A Pydantic AI model name, e.g. `anthropic:claude-sonnet-5-5`, with the provider's API key in the environment. The agents then use that model with the same tools. |
| `DEMO_HOST` / `DEMO_PORT` | `127.0.0.1` / `8008` | Where it listens |

The client reads `GET /config.json` at startup, which returns the homeserver URL,
server name and brand. That lets one build serve every server.
