FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --extra all

RUN useradd --create-home --uid 10001 fcs && mkdir -p /data && chown fcs /data
USER fcs
ENV PATH="/app/.venv/bin:$PATH" \
    FCS_SIGNING_KEY_PATH=/data/signing.key \
    FCS_MEDIA__STORE_PATH=/data/media
VOLUME /data
EXPOSE 8008
CMD ["fcs", "run", "--host", "0.0.0.0", "--port", "8008"]
