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
| GET | `{prefix}/_matrix/media/v3/download/{serverName}/{mediaId}[/{fileName}]` | no | 404 `M_NOT_FOUND` unless `media.allow_unauthenticated_download` is true |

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

`_download()` calls `MediaService.get(server_name, media_id)`, which raises 404
`M_NOT_FOUND` when:

- `server_name` is not this server (the message is "Remote media is not
  supported"),
- the media ID does not match `^[A-Za-z0-9_-]{1,255}$` (this also blocks path
  traversal; see the test below),
- there is no `media` row, or the row is quarantined,
- the file is missing on disk.

It also returns 404 (and logs a warning) when the row exists but the store has
no file.

When the store has the file on local disk, the response is a Starlette
`FileResponse` (which handles range requests). Otherwise it is a
`StreamingResponse` with a `Content-Length`. Both have:

| Header | Value |
|---|---|
| `Content-Type` | The stored content type (as sent by the uploader) |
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
volume); nothing in the code replicates files.

## Settings (`MediaSettings` in `settings.py`)

| Setting | Env variable | Default | Meaning |
|---|---|---|---|
| `backend` | `FCS_MEDIA__BACKEND` | `local` | Storage backend (see [Storage](#storage)) |
| `store_path` | `FCS_MEDIA__STORE_PATH` | `media_store` | Root directory for files |
| `max_upload_bytes` | `FCS_MEDIA__MAX_UPLOAD_BYTES` | 50 MiB | Upload limit; also reported as `m.upload.size` |
| `max_bytes_per_user` | `FCS_MEDIA__MAX_BYTES_PER_USER` | `None` | Optional per-user storage quota in bytes |
| `allow_unauthenticated_download` | `FCS_MEDIA__ALLOW_UNAUTHENTICATED_DOWNLOAD` | `false` | Enables the legacy `/_matrix/media/v3/download` path |

## Administration

All under `{prefix}/_fcs/admin/v1`, server admins only (`require_admin` in
`api/admin.py`). Each change is written to the admin audit log.

| Method | Path | Effect |
|---|---|---|
| GET | `/media` | List media, newest first; `limit` (default 100), `from` (offset), `user_id`, `quarantined` filters |
| POST | `/media/{mediaId}/quarantine` | Sets `quarantined = true`; downloads return 404 |
| POST | `/media/{mediaId}/unquarantine` | Clears the flag; the file is served again |
| DELETE | `/media/{mediaId}` | Deletes the row in a transaction, then `MediaService.delete_file()` unlinks the file |

`delete_file()` only acts on IDs matching the media ID pattern and ignores a
missing file. Deleting media does not touch events that reference the `mxc://`
URI. `GET /_fcs/admin/v1/server` reports the total media count and bytes.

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
