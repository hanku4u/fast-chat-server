FROM mcr.microsoft.com/devcontainers/python:1-3.13-bookworm

# uv, pinned to the same version as the production image.
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /uvx /bin/

# Directories that become named volumes: created here so the volumes are owned
# by the vscode user rather than root.
RUN mkdir -p /home/vscode/.cache/uv /data \
    && chown -R vscode:vscode /home/vscode/.cache /data
