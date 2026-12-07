# fast-chat-server documentation

Start with the [project README](../README.md) for what the server is, how to
mount it and how to run it. These pages go one level deeper, one page per part
of the code. The code is the reference where a page and the code disagree;
please fix the page.

## Overview

| Page | Covers |
|---|---|
| [getting-started.md](getting-started.md) | Step by step for people new to running software: install, a chat server, your team, agents, everyone's own AI provider, agents in GitLab, Jira and Confluence, backups |
| [quickstart.md](quickstart.md) | Running the demo, and mounting the server with an agent in your own FastAPI app |
| [architecture.md](architecture.md) | Layers, `MatrixServer`, mounting with `install()`, lifespan and shutdown, the write path and fan-out, workers |
| [configuration.md](configuration.md) | Every setting (`FCS_` environment variables), the `fcs` CLI, Docker and Compose |
| [releasing.md](releasing.md) | Packaging, publishing to PyPI with GitHub Actions, and making a release |
| [ROADMAP.md](ROADMAP.md) | What is missing or partial, and what to build next |
| [PLAN.md](PLAN.md) | The original design plan and decisions log (historical) |
| [frontend-guide.md](frontend-guide.md) | For frontend teams: matrix-js-sdk with this server |
| [company-tools.md](company-tools.md) | For tool authors: agent tools for GitLab, Jira, Confluence and other company services, acting with the asker's access; testing them; corporate networks |

## Modules

| Page | Code |
|---|---|
| [core.md](core.md) | `core/`: canonical JSON, signing, hashing, redaction, room versions, auth rules, state resolution v2 |
| [storage.md](storage.md) | `storage/`: `Database` on SQLite and Postgres, models, streams, Alembic migrations |
| [bus.md](bus.md) | `bus/`: in-memory and Redis/Dragonfly pub/sub and cache |
| [authentication.md](authentication.md) | `services/sso.py`, `services/auth.py`, `services/passwords.py`, `api/client/auth.py`: GitLab SSO, groups, passwords, dev login, tokens, devices |
| [events-and-state.md](events-and-state.md) | `services/events.py`, `state.py`, `serialize.py`, `notifier.py`: the event pipeline and state storage |
| [client-api.md](client-api.md) | `api/client/`, `services/rooms.py`, `spaces.py`, `sync.py`, `ephemeral.py`: the Client-Server API |
| [media.md](media.md) | `services/media.py`, `services/remote_media.py`, `media_store/`, `api/media.py`: uploads and downloads, local and S3 storage, media from other servers |
| [federation.md](federation.md) | `federation/`, `api/federation/`, `api/keys.py`: the Server-Server API |
| [agents.md](agents.md) | `agents/`, `services/llm_providers.py`, `services/connections.py`: Pydantic AI agents as Matrix users, on the server's model or each person's own provider, acting with people's own access to company services |
| [admin.md](admin.md) | `services/admin.py`, `api/admin.py`: the admin API |
| [observability.md](observability.md) | `observability.py`, `api/metrics.py`: Prometheus metrics and OpenTelemetry tracing |
| [testing.md](testing.md) | `testing/`, `tests/`: the harness, mock GitLab, backends, CI |
