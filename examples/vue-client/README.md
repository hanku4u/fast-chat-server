# Example Vue client

A minimal Vue 3 + `matrix-js-sdk` client for fast-chat-server: GitLab SSO login,
room list, a live timeline, sending messages, starting a direct chat with an agent
from `GET /_fcs/v1/agents`, and approve/deny buttons for agent tool approvals.

```bash
npm install
VITE_HOMESERVER_URL=https://chat.eng.corp.example/chat npm run dev
```

Add the dev server's URL (for example `http://localhost:5173/*`) to the server's
`auth.sso_redirect_allowlist`, and its origin to `cors.allow_origins`.

It's intentionally small; see [`docs/frontend-guide.md`](../../docs/frontend-guide.md)
for the details it leaves out.
