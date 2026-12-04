FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# Behind a TLS-inspecting proxy, pass its CA bundle as a build secret (used for
# downloads only, never copied into the image):
#   docker build --secret id=ca_bundle,src=/path/to/ca-bundle.crt .
# uv comes from PyPI (pinned), so the build needs no other registry than Docker Hub.
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -f /run/secrets/ca_bundle ]; then export PIP_CERT=/run/secrets/ca_bundle; fi; \
    pip install --no-cache-dir uv==0.11.32
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -f /run/secrets/ca_bundle ]; then export SSL_CERT_FILE=/run/secrets/ca_bundle; fi; \
    uv sync --frozen --no-dev --extra all

RUN useradd --create-home --uid 10001 fcs && mkdir -p /data && chown fcs /data
USER fcs
ENV PATH="/app/.venv/bin:$PATH" \
    FCS_SIGNING_KEY_PATH=/data/signing.key \
    FCS_MEDIA__STORE_PATH=/data/media
VOLUME /data
EXPOSE 8008
CMD ["fcs", "run", "--host", "0.0.0.0", "--port", "8008"]
