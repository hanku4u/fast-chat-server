#!/usr/bin/env bash
# Runs the demo homeserver (with the web client and scripted agents) against
# the container's Postgres and Redis, plus the mock GitLab.
#
#   .devcontainer/dev-server.sh            http://localhost:8008
#
# Sign in as alice, bob or admin (a server admin); the mock GitLab has no
# passwords. Ctrl+C stops both. For the Vite dev server with hot reload, run
# this, then in another terminal:
#   cd examples/vue-client && VITE_HOMESERVER_URL=http://localhost:8008/chat npm run dev
set -euo pipefail
cd "$(dirname "$0")/.."

# Settings live here, not in the container's environment, so they don't leak
# into the test suite.
export FCS_SERVER_NAME=localhost
export FCS_PUBLIC_BASEURL=http://localhost:8008/chat
export FCS_DATABASE_URL=postgresql+asyncpg://fcs:fcs@postgres:5432/fcs
export FCS_REDIS_URL=redis://redis:6379/0
export FCS_SIGNING_KEY_PATH=/data/signing.key
export FCS_MEDIA__STORE_PATH=/data/media
export FCS_FEDERATION__MODE=disabled
export FCS_AUTH__GITLAB__ISSUER=http://localhost:9000
export FCS_AUTH__GITLAB__CLIENT_ID=fcs
export FCS_AUTH__GITLAB__CLIENT_SECRET=secret
export FCS_AUTH__GITLAB__ADMIN_GROUPS='["eng/chat-admins"]'
export FCS_AUTH__SSO_REDIRECT_ALLOWLIST='["http://localhost:8008/*", "http://localhost:5173/*"]'
export FCS_CORS__ALLOW_ORIGINS='["http://localhost:8008", "http://localhost:5173"]'
export FCS_ENABLE_DOCS=true

if [ ! -d examples/vue-client/dist ]; then
  (cd examples/vue-client && npm run build)
fi

uv run fcs mock-oidc --port 9000 &
oidc=$!
trap 'kill $oidc 2>/dev/null || true' EXIT

uv run python examples/demo/server.py
