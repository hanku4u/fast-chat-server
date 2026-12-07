# Media

The media repository stores files uploaded by local users in a media store,
with metadata in the database. Code: `services/media.py` (`MediaService`),
`media_store/` (the storage backends) and `api/media.py` (routes). Admin
operations are in `services/admin.py` and `api/admin.py`. Paths are relative to
`src/fast_chat_server`.

## Endpoints

`api/media.py` defines two routers. `app.py` mounts them in different sub-apps,
both with the client CORS settings (`cors.allow_origins`):

- `client_router` (prefix `/v1/media`) is included in the Client-Server API
  app at `{prefix}/_matrix/client`.
- `legacy_router` (prefix `/v3`) is its own sub-app at `{prefix}/_matrix/media`.

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `{prefix}/_matrix/media/v3/upload` | yes | The only upload endpoint. Optional `filename` query parameter |
| GET | `{prefix}/_matrix/client/v1/media/config` | yes | `{"m.upload.size": max_upload_bytes}` |
| GET | `{prefix}/_matrix/media/v3/config` | yes | Same response |
| GET | `{prefix}/_matrix/client/v1/media/download/{serverName}/{mediaId}[/{fileName}]` | yes | Authenticated download |
| GET | `{prefix}/_matrix/client/v1/media/thumbnail/{serverName}/{mediaId}` | yes | Returns the original file; `width`, `height`, `method` are not read |
| GET | `{prefix}/_matrix/media/v3/download/{serverName}/{mediaId}[/{fileName}]` | no | 404 `M_NOT_FOUND` unless `media.allow_unauthenticated_download` is true. `allow_remote=false` serves only copies already kept, never fetches |
| GET | `/_matrix/federation/v1/media/download/{mediaId}` | `X-Matrix` | Other servers download our uploads (`api/federation/media.py`); see [Media across servers](#media-across-servers) |
| GET | `/_matrix/federation/v1/media/thumbnail/{mediaId}` | `X-Matrix` | Same, returns the original file |

Not implemented (404 `M_UNRECOGNIZED`): the legacy `/_matrix/media/v3/thumbnail`
path, `preview_url` (both prefixes), asynchronous upload (`POST
/_matrix/media/v1/create`, `PUT /_matrix/media/v3/upload/{serverName}/{mediaId}`).

### Upload

`upload()` in `api/media.py`:

1. If a `Content-Length` header is present and larger than `max_upload_bytes`,
   413 `M_TOO_LARGE` before reading the body. A `Content-Length` that isn't an
   integer is 400 `M_INVALID_PARAM`.
2. Calls `MediaService.upload(user_id, request.stream(), content_type, filename)`
   with the request's `Content-Type` (default `application/octet-stream`).

`MediaService.upload()`:

1. If `max_bytes_per_user` is set and the user's stored media already reaches
   it, 413 `M_TOO_LARGE`.
2. Generates a 24-character media ID (`random_string(24)`, ASCII letters and
   digits) and streams the body to a uniquely named `.tmp` file in the store's
   staging directory, computing the SHA-256 as it goes. The body is never held
   in memory whole. Past `max_upload_bytes` it stops with 413 (this covers
   chunked uploads without `Content-Length`).
3. Checks the quota again with the real size.
4. Stores the file (`MediaStore.put`), then inserts the `media` row in a
   transaction. If the insert fails, the stored file is deleted again, so every
   row has a file.
5. Deletes the `.tmp` file in a `finally`, so a failure at any step leaves no
   file behind.

It returns `mxc://{server_name}/{media_id}`, which the endpoint returns as
`content_uri`. The quota is the sum of `size` over all of the user's `media`
rows, quarantined ones included; media deleted by an admin no longer counts.
It is approximate under concurrency: two uploads that start together both see
the same usage.

### Download and thumbnail

`_download()` calls `MediaService.get(server_name, media_id)`. When
`server_name` is another server, it goes to `RemoteMediaService` (see
[Media across servers](#media-across-servers)). For this server's media it
raises 404 `M_NOT_FOUND` when:

- the media ID does not match `^[A-Za-z0-9_-]{1,255}$` (this also blocks path
  traversal; see the test below),
- there is no `media` row, or the row is quarantined,
- the row exists but the store has no file (this also logs a warning).

When the store has the file on local disk, the response is a Starlette
`FileResponse` (which handles range requests). Otherwise it is a
`StreamingResponse` with a `Content-Length`. Both have:

| Header | Value |
|---|---|
| `Content-Type` | The stored content type (as sent by the uploader), or `application/octet-stream` if it can't be sent as a header (`safe_content_type`) |
| `Content-Disposition` | `inline` for the types in `INLINE_TYPES` (PNG, JPEG, GIF, WebP, plain text, MP3, Ogg audio, MP4, WebM), else `attachment`; `filename*=utf-8''...` from the URL's `fileName` or the stored upload name |
| `Content-Security-Policy` | `sandbox; default-src 'none'; script-src 'none'; ...` |
| `Cross-Origin-Resource-Policy` | `cross-origin` |

The thumbnail endpoint uses the same function, so it returns the original file.

## Storage

`MediaService` stores files in a `MediaStore` (`media_store/base.py`), chosen by
`media.backend` and created when the server starts (`MediaService.start()`).
A store only moves bytes, by key:

| Method | Does |
|---|---|
| `put(key, source)` | Stores a finished local file (moving it when it can) |
| `get(key)` | Returns a `StoredFile` (`size`, `chunks()`, and `path` when on local disk) or `None` |
| `delete(key)` | Deletes; no error if missing |
| `list_keys()` | Every stored key, for maintenance |
| `staging_dir` | A local directory where files are received before `put` |

A key is a `/`-separated relative path. `check_key()` rejects empty segments,
`.` and `..`, and characters outside `A-Z a-z 0-9 . _ : [ ] = -`, so a key can
never point outside the store. A local upload's key is `local_key(media_id)`:
the first two characters of the media ID, then the ID.

### Local disk (`backend = "local"`)

`LocalStore` (`media_store/local.py`) keeps files under
`settings.media.store_path` (default `media_store`, relative to the process's
working directory), one file per key:

```
media_store/
  Ab/
    AbX3kq...   # file named by media ID, no extension
  tmp/          # uploads being received (staging_dir)
```

Because the staging directory is inside the store, `put` is a rename.

Metadata is in the `media` table (`storage/models.py`, class `Media`):
`media_id` (primary key), `content_type`, `upload_name`, `size`, `sha256`,
`user_id` (uploader), `created_ts`, `quarantined`. The SHA-256 is recorded but
not used for deduplication.

With several workers, every worker must see the same `store_path` (a shared
volume); nothing in the code replicates files. Or use S3.

### S3 and S3-compatible stores (`backend = "s3"`)

`S3Store` (`media_store/s3.py`, needs `pip install 'fast-chat-server[s3]'`,
which brings `aiobotocore`) keeps each key as the object `<prefix><key>` in
`media.s3.bucket`. It works with AWS S3 and with S3-compatible services: set
`endpoint_url`, and for Ceph RGW or MinIO usually `force_path_style`. All
workers share the bucket, so no shared disk is needed.

```bash
FCS_MEDIA__BACKEND=s3
FCS_MEDIA__S3__BUCKET=chat-media
FCS_MEDIA__S3__ENDPOINT_URL=https://rgw.example.com   # leave out for AWS
FCS_MEDIA__S3__FORCE_PATH_STYLE=true                  # Ceph RGW, MinIO
FCS_MEDIA__S3__REGION=us-east-1
FCS_MEDIA__S3__ACCESS_KEY_ID=...                      # or the AWS credential chain
FCS_MEDIA__S3__SECRET_ACCESS_KEY=...
```

- **Client:** one long-lived client, opened when the server starts. Checksums
  are only sent when an operation requires them
  (`request_checksum_calculation="when_required"`), because some S3-compatible
  services reject the newer default ones. Retries: 3 attempts, standard mode.
- **`put`:** files up to 16 MiB are one `PutObject`; larger files are a
  multipart upload in 16 MiB parts, read one part at a time. A failed multipart
  upload is aborted.
- **`get`:** a `HeadObject` for the size; the body (`GetObject`) is only opened
  when the response streams it.
- **Staging:** uploads and remote fetches are received in
  `<system temp dir>/fcs-media-staging` (set `TMPDIR` to move it) before they go
  to the bucket. It needs room for the largest file times the concurrent uploads.
- **`list_keys`:** `ListObjectsV2` under the prefix; objects that aren't valid
  keys are ignored.
- **Redirects:** with `redirect_downloads`, client downloads (`/_matrix/client/v1/media/download`
  and the legacy path) answer `307` with a presigned `GetObject` URL that sets
  `Content-Type` and `Content-Disposition`, and `Cache-Control: no-store`. The
  bucket then needs CORS allowing the web client's origin, and the server's
  `Content-Security-Policy` is not on the file's response. Federation downloads
  never redirect.

The bucket needs `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`,
`s3:ListBucket` and `s3:AbortMultipartUpload` for the configured credentials.
To move existing files from disk into the bucket, see `fcs media
copy-from-local` in [`configuration.md`](configuration.md#fcs-media-).

## Media across servers

An `mxc://` URI names the server that holds the file. Each server keeps its own
users' uploads in its own store; other servers download them over federation
and keep a copy. Servers never share storage.

### Serving our uploads (`api/federation/media.py`)

`GET /_matrix/federation/v1/media/download/{mediaId}` (and `/thumbnail/`, which
returns the original) require a valid `X-Matrix` signature from a server that
`federation.allows()`. They serve only this server's uploads
(`MediaService.get_local`), never copies of other servers' media; quarantined or
unknown IDs are 404. The body is the spec's `multipart/mixed` with exactly two
parts, written as a stream by `federation/multipart.py:write_media`:

```
--<boundary>
Content-Type: application/json

{}
--<boundary>
Content-Type: image/png
Content-Disposition: inline; filename*=utf-8''chart.png

<the file>
--<boundary>--
```

### Fetching other servers' media (`services/remote_media.py`)

`RemoteMediaService.get(origin, media_id)`:

1. If `remote_media` has a row for `(origin, media_id)` and the store has the
   file, serve it (404 if quarantined). `last_access_ts` is refreshed at most
   hourly. A row whose file is missing is fetched again.
2. Otherwise, 404 unless `media.remote_fetch` is on, federation allows the
   origin, and the request allows fetching (not `allow_remote=false`).
3. Fetch, with concurrent requests for the same media sharing one download
   (per process). The whole fetch is limited to `remote_timeout_seconds`:
   - A signed `GET /_matrix/federation/v1/media/download/{mediaId}` on the origin
     (`FederationClient.stream`), parsed as it arrives by `read_media`, which
     writes the file to the staging directory and stops past
     `media.remote_limit` (`remote_max_bytes`, else `max_upload_bytes`).
   - If the media part is a `Location` redirect, one unsigned `GET` of that URL.
     Only `https` is followed, never to an IP literal outside the global range
     (`check_redirect`), and the target's own redirects are not followed. Host
     names are not resolved first, so a name that resolves to a private address
     is not caught; with `federation.mode = "open"`, block outbound traffic from
     the server to private ranges at the network level as well.
   - If the origin answers `404` or `400` with `M_UNRECOGNIZED` (a server from
     before spec v1.11), the deprecated `GET /_matrix/media/v3/download/{origin}/{mediaId}?allow_remote=false`.
4. Store the file under `remote/<origin>/<first 2 chars>/<media_id>` and insert
   (or update) the `remote_media` row: content type, file name (from the
   part's `Content-Disposition`), size, SHA-256, `fetched_ts`, `last_access_ts`.
   If another worker inserted the same row at the same moment, its row is used
   (both wrote the same key).

Errors returned to the client:

| Cause | Response |
|---|---|
| The origin says 404, or fetching isn't allowed | 404 `M_NOT_FOUND` |
| Larger than the limit, or the origin says `M_TOO_LARGE` | 502 `M_TOO_LARGE` |
| The origin says 504 `M_NOT_YET_UPLOADED` | 504 `M_NOT_YET_UPLOADED` (not remembered) |
| Unreachable, timed out, malformed response, refused redirect | 502 `M_UNKNOWN` "Couldn't fetch the media from …" |

Failures other than `M_NOT_YET_UPLOADED` are remembered in memory for
`remote_retry_seconds`, during which the same error is returned without asking
the origin again.

Downloads of remote media get the same `Content-Type`, `Content-Disposition`
and `Content-Security-Policy` rules as local media.

### Keeping and expiring copies

Copies are kept until nobody has viewed them for `media.remote_cache_days`
(default 30; `0` keeps them forever). Serving a copy refreshes its
`last_access_ts` at most hourly.

- **The sweep:** `RemoteMediaService` starts a task with the server (when
  `remote_cache_days > 0`). It first runs a minute after startup, then hourly.
  Each run takes a lease on the bus (`Cache.add`, set-if-absent with an expiry,
  `SET ... NX PX` on Redis), so with several workers only one sweeps per hour.
- **`purge_remote_copies(db, store, older_than_ms)`:** selects copies with
  `last_access_ts` older than the cutoff that aren't quarantined, 500 at a time,
  oldest first. It deletes each file, then the rows (only if still older than
  the cutoff). If a file can't be deleted, its row stays and the run stops after
  that batch, so a store error doesn't loop.
- **Quarantined copies** are never removed: removing the row would let the media
  be fetched again. Admins can quarantine media before anyone fetches it (a
  placeholder row).
- A copy removed while someone views it is fetched again on the next request.

The admin API, the admin console (Media, "From other servers") and
`fcs media purge-remote` use the same function. See [`admin.md`](admin.md).

## Settings (`MediaSettings` in `settings.py`)

| Setting | Env variable | Default | Meaning |
|---|---|---|---|
| `backend` | `FCS_MEDIA__BACKEND` | `local` | Storage backend: `local` or `s3` (see [Storage](#storage)) |
| `s3.*` | `FCS_MEDIA__S3__*` | | The S3 store; see [`configuration.md`](configuration.md#medias3-s3settings) |
| `store_path` | `FCS_MEDIA__STORE_PATH` | `media_store` | Root directory for files |
| `max_upload_bytes` | `FCS_MEDIA__MAX_UPLOAD_BYTES` | 50 MiB | Upload limit; also reported as `m.upload.size` |
| `max_bytes_per_user` | `FCS_MEDIA__MAX_BYTES_PER_USER` | `None` | Optional per-user storage quota in bytes |
| `allow_unauthenticated_download` | `FCS_MEDIA__ALLOW_UNAUTHENTICATED_DOWNLOAD` | `false` | Enables the legacy `/_matrix/media/v3/download` path |
| `remote_fetch` | `FCS_MEDIA__REMOTE_FETCH` | `true` | Fetch other servers' media over federation for local users (only servers federation allows) |
| `remote_max_bytes` | `FCS_MEDIA__REMOTE_MAX_BYTES` | `None` (= `max_upload_bytes`) | Largest remote file to fetch |
| `remote_timeout_seconds` | `FCS_MEDIA__REMOTE_TIMEOUT_SECONDS` | `60` | Limit for a whole remote fetch |
| `remote_retry_seconds` | `FCS_MEDIA__REMOTE_RETRY_SECONDS` | `30` | How long a failed fetch is remembered before trying again (0: never remembered) |
| `remote_cache_days` | `FCS_MEDIA__REMOTE_CACHE_DAYS` | `30` | Remove copies not viewed for this many days (0: keep forever) |

## Administration

All under `{prefix}/_fcs/admin/v1`, server admins only (`require_admin` in
`api/admin.py`). Each change is written to the admin audit log.

| Method | Path | Effect |
|---|---|---|
| GET | `/media` | List media, newest first; `limit` (default 100), `from` (offset), `user_id`, `quarantined` filters |
| POST | `/media/{mediaId}/quarantine` | Sets `quarantined = true`; downloads return 404 |
| POST | `/media/{mediaId}/unquarantine` | Clears the flag; the file is served again |
| DELETE | `/media/{mediaId}` | Deletes the row in a transaction, then `MediaService.delete_file()` deletes the file from the store |
| GET | `/media/remote` | List copies of other servers' media, most recently viewed first; `limit`, `from`, `origin`, `quarantined` filters |
| POST | `/media/remote/purge` | Removes copies not viewed for `older_than_days` (body; default `media.remote_cache_days`). Quarantined copies are kept |
| POST | `/media/remote/{origin}/{mediaId}/quarantine` | Blocks a remote media ID; works before it was ever fetched (a placeholder row) |
| POST | `/media/remote/{origin}/{mediaId}/unquarantine` | Clears the flag; a placeholder that was never fetched is removed |
| DELETE | `/media/remote/{origin}/{mediaId}` | Removes the copy (row and file); it is fetched again if someone asks for it |

`delete_file()` only acts on IDs matching the media ID pattern and ignores a
missing file. Deleting media does not touch events that reference the `mxc://`
URI. `GET /_fcs/admin/v1/server` reports the media count and bytes, the
backend, and the count and bytes of remote copies.

## Tests

- `tests/integration/test_rooms.py::test_media`: upload via the legacy path,
  authenticated download (content and `Content-Type`), 401 without a token, 404
  on the legacy download with the default settings, 404 for `..%2F..%2Fetc`.
- `tests/integration/test_api_ops_fixes.py`: `test_failed_upload_leaves_no_file`
  (a failed database insert leaves nothing on disk) and `test_media_quota`
  (413 once `max_bytes_per_user` would be passed).
- `tests/integration/test_admin.py::test_media_admin`: listing, quarantine and
  unquarantine (download 404/200), deletion removes the row and the file.
- `tests/e2e/js/e2e.mjs`: `uploadContent` and an authenticated download with
  `matrix-js-sdk`.
- `tests/integration/test_federated_media.py`: two servers. Fetch and keep (served
  with the origin down), one fetch for concurrent requests, the federation
  endpoint (signature required, the two-part body, quarantine), copies not served
  onwards, failures (404, unreachable and remembered, too large leaves nothing),
  `remote_fetch` off, `allow_remote=false`, a pre-v1.11 server, redirects
  (followed, and refused into private addresses), a 1 MiB file, expiry of unused
  copies, and the remote media admin API.
- `tests/unit/test_media_store.py`: the store contract, run against both
  backends (S3 on moto's in-process server, or a real service with
  `FCS_TEST_S3_ENDPOINT`, `FCS_TEST_S3_ACCESS_KEY`, `FCS_TEST_S3_SECRET_KEY`).
- `tests/unit/test_media_store_s3.py`: multipart uploads (and aborting a failed
  one), the prefix, presigned URLs, settings validation.
- `tests/integration/test_media.py`: streamed downloads, a missing file is a
  404, a failed store leaves no row, a server on S3 (upload, streamed download,
  admin delete), redirect downloads, remote copies kept in the bucket,
  `fcs media copy-from-local` / `check` moving a server from disk to S3, and
  `fcs media purge-remote`.
- `tests/unit/test_multipart.py`: the multipart reader and writer, split at every
  chunk size, malformed bodies, the size limit.
- `examples/vue-client/tests/federation.mjs`: an image posted on each server
  displays for the user on the other.
