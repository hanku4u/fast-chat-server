"""Shared fixtures.

Backends are selected by environment variables so CI can run the same suite in
a matrix:

* ``FCS_TEST_DATABASE_URL``: a Postgres URL. Tests using ``db`` run against
  SQLite (a temporary file) *and* this database. The database is wiped before each test.
* ``FCS_TEST_REDIS_URL``: a Redis or Dragonfly URL. Redis-backed bus tests are
  skipped without it. The selected DB index is flushed before each test.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from fast_chat_server.storage import Database

POSTGRES_URL = os.environ.get("FCS_TEST_DATABASE_URL")
REDIS_URL = os.environ.get("FCS_TEST_REDIS_URL")

# "sqlite" becomes a fresh file per test (see ``database_url``): in-memory SQLite
# shares one connection between sessions, which background tasks can disturb.
DATABASE_PARAMS = [pytest.param("sqlite", id="sqlite")]
if POSTGRES_URL:
    DATABASE_PARAMS.append(pytest.param(POSTGRES_URL, id="postgres"))


async def reset_postgres(url: str) -> None:
    db = Database(url)
    async with db.engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await db.close()


@pytest.fixture(params=DATABASE_PARAMS)
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path}/fcs.db"
    return str(request.param)


@pytest.fixture
async def db(database_url: str) -> AsyncIterator[Database]:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)
    database = Database(database_url)
    try:
        yield database
    finally:
        await database.close()


# --- S3 -------------------------------------------------------------------------------
#
# The S3 media store tests run against moto's S3 server in this process. Set
# FCS_TEST_S3_ENDPOINT (with FCS_TEST_S3_ACCESS_KEY / FCS_TEST_S3_SECRET_KEY) to
# run them against a real S3-compatible service instead, such as MinIO or Ceph RGW.

S3_ENDPOINT = os.environ.get("FCS_TEST_S3_ENDPOINT")


@pytest.fixture(scope="session")
def s3_endpoint() -> Iterator[str]:
    if S3_ENDPOINT:
        yield S3_ENDPOINT
        return
    from moto.server import ThreadedMotoServer

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.stop()


@pytest.fixture
def s3_settings(s3_endpoint: str) -> dict[str, Any]:
    """Settings for a new, empty bucket (as a dict for ``media.s3``)."""
    import boto3

    settings: dict[str, Any] = {
        "bucket": f"fcs-test-{uuid.uuid4().hex[:12]}",
        "prefix": "media/",
        "region": "us-east-1",
        "endpoint_url": s3_endpoint,
        "force_path_style": True,
        "access_key_id": os.environ.get("FCS_TEST_S3_ACCESS_KEY", "testing"),
        "secret_access_key": os.environ.get("FCS_TEST_S3_SECRET_KEY", "testing"),
    }
    boto3.client(
        "s3",
        region_name="us-east-1",
        endpoint_url=s3_endpoint,
        aws_access_key_id=settings["access_key_id"],
        aws_secret_access_key=settings["secret_access_key"],
    ).create_bucket(Bucket=settings["bucket"])
    return settings
