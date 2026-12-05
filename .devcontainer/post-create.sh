#!/usr/bin/env bash
# Runs once when the dev container is created.
set -euo pipefail
cd "$(dirname "$0")/.."

# Docker creates the node_modules volume as root.
sudo chown vscode:vscode examples/vue-client/node_modules

uv sync --all-extras
(cd examples/vue-client && npm ci --no-audit --no-fund && npm run build)

echo
echo "Ready. Start the server with: .devcontainer/dev-server.sh"
