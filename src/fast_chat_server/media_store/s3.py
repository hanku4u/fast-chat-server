"""Media in S3 or an S3-compatible store (``media.backend = "s3"``, needs the ``s3`` extra).

Works with AWS S3 and with S3-compatible services such as Ceph RGW, MinIO and
Cloudflare R2 (set ``endpoint_url``; Ceph and MinIO usually also need
``force_path_style``). Objects are stored under ``<prefix><key>``.

- Files up to ``MULTIPART_THRESHOLD`` go up in one ``PutObject``; larger ones as a
  multipart upload, one part in memory at a time.
- ``get`` is a ``HeadObject``; the body is fetched only when ``chunks()`` is read,
  so a download that is redirected (``redirect_downloads``) never opens it.
- Checksums are sent only when an operation requires them, which S3-compatible
  services that don't support the newer default checksums accept.
"""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fast_chat_server.media_store.base import MediaStore, StoredFile, check_key

if TYPE_CHECKING:
    from fast_chat_server.settings import S3Settings

CHUNK_SIZE = 64 * 1024
MULTIPART_THRESHOLD = 16 * 1024 * 1024
PART_SIZE = 16 * 1024 * 1024  # S3's minimum is 5 MiB (except the last part)


def _missing(exc: Exception) -> bool:
    """Whether a botocore ClientError means "no such object"."""
    response = getattr(exc, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in ("404", "NoSuchKey", "NotFound") or status == 404


class S3Store(MediaStore):
    name = "s3"

    def __init__(self, settings: S3Settings, staging_dir: Path | None = None) -> None:
        if not settings.bucket:
            raise ValueError("media.s3.bucket is required for the s3 backend")
        self.settings = settings
        self.bucket = settings.bucket
        self.prefix = settings.prefix
        self._staging = staging_dir or Path(tempfile.gettempdir()) / "fcs-media-staging"
        self._stack: contextlib.AsyncExitStack | None = None
        self._client: Any = None
        self._lock = asyncio.Lock()

    # --- lifecycle -------------------------------------------------------------------

    async def start(self) -> None:
        await self._get_client()

    async def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        async with self._lock:
            if self._client is None:
                try:
                    from aiobotocore.config import AioConfig
                    from aiobotocore.session import get_session
                except ImportError as exc:
                    raise RuntimeError(
                        "media.backend is s3, which needs the s3 extra: "
                        f"pip install 'fast-chat-server[s3]' ({exc})"
                    ) from exc
                s = self.settings
                config = AioConfig(
                    s3={"addressing_style": "path" if s.force_path_style else "auto"},
                    request_checksum_calculation="when_required",
                    response_checksum_validation="when_required",
                    connect_timeout=s.connect_timeout_seconds,
                    read_timeout=s.read_timeout_seconds,
                    retries={"max_attempts": 3, "mode": "standard"},
                )
                kwargs: dict[str, Any] = {"config": config}
                if s.region:
                    kwargs["region_name"] = s.region
                if s.endpoint_url:
                    kwargs["endpoint_url"] = s.endpoint_url
                if s.access_key_id and s.secret_access_key:
                    kwargs["aws_access_key_id"] = s.access_key_id
                    kwargs["aws_secret_access_key"] = s.secret_access_key.get_secret_value()
                stack = contextlib.AsyncExitStack()
                self._client = await stack.enter_async_context(
                    get_session().create_client("s3", **kwargs)
                )
                self._stack = stack
        return self._client

    async def close(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()
        self._stack = None
        self._client = None

    def object_key(self, key: str) -> str:
        return self.prefix + check_key(key)

    # --- MediaStore ------------------------------------------------------------------

    @property
    def staging_dir(self) -> Path:
        self._staging.mkdir(parents=True, exist_ok=True)
        return self._staging

    async def put(self, key: str, source: Path) -> None:
        client = await self._get_client()
        obj = self.object_key(key)
        size = (await asyncio.to_thread(source.stat)).st_size
        if size <= MULTIPART_THRESHOLD:
            data = await asyncio.to_thread(source.read_bytes)
            await client.put_object(Bucket=self.bucket, Key=obj, Body=data)
            return
        upload = await client.create_multipart_upload(Bucket=self.bucket, Key=obj)
        upload_id = upload["UploadId"]
        try:
            parts = []
            with source.open("rb") as fh:
                number = 1
                while data := await asyncio.to_thread(fh.read, PART_SIZE):
                    resp = await client.upload_part(
                        Bucket=self.bucket,
                        Key=obj,
                        UploadId=upload_id,
                        PartNumber=number,
                        Body=data,
                    )
                    parts.append({"ETag": resp["ETag"], "PartNumber": number})
                    number += 1
            await client.complete_multipart_upload(
                Bucket=self.bucket,
                Key=obj,
                UploadId=upload_id,
                MultipartUpload={"Parts": parts},
            )
        except BaseException:
            with contextlib.suppress(Exception):
                await client.abort_multipart_upload(Bucket=self.bucket, Key=obj, UploadId=upload_id)
            raise

    async def get(self, key: str) -> StoredFile | None:
        client = await self._get_client()
        obj = self.object_key(key)
        try:
            head = await client.head_object(Bucket=self.bucket, Key=obj)
        except Exception as exc:
            if _missing(exc):
                return None
            raise

        async def chunks() -> AsyncIterator[bytes]:
            resp = await client.get_object(Bucket=self.bucket, Key=obj)
            async with resp["Body"] as body:
                while chunk := await body.read(CHUNK_SIZE):
                    yield chunk

        return StoredFile(size=int(head["ContentLength"]), chunks=chunks)

    async def delete(self, key: str) -> None:
        client = await self._get_client()
        await client.delete_object(Bucket=self.bucket, Key=self.object_key(key))

    async def list_keys(self) -> AsyncIterator[str]:
        client = await self._get_client()
        paginator = client.get_paginator("list_objects_v2")
        async for page in paginator.paginate(Bucket=self.bucket, Prefix=self.prefix):
            for item in page.get("Contents", []):
                key = str(item["Key"])[len(self.prefix) :]
                try:
                    yield check_key(key)
                except ValueError:
                    continue  # not ours (another tool writing under the prefix)

    async def download_url(
        self, key: str, content_type: str, content_disposition: str
    ) -> str | None:
        if not self.settings.redirect_downloads:
            return None
        client = await self._get_client()
        url: str = await client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": self.object_key(key),
                "ResponseContentType": content_type,
                "ResponseContentDisposition": content_disposition,
            },
            ExpiresIn=self.settings.redirect_expiry_seconds,
        )
        return url
