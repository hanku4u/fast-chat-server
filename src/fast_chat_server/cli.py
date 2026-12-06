"""``fcs`` command line. Configuration comes from ``FCS_*`` environment variables."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

from fast_chat_server.core.signing import SigningKey


def _cmd_gen_key(args: argparse.Namespace) -> int:
    key = SigningKey.generate()
    if args.output is None:
        print(key.to_line())
        return 0
    path = Path(args.output)
    if path.exists():
        print(f"refusing to overwrite {path}", file=sys.stderr)
        return 1
    from fast_chat_server.core.signing import load_or_create_signing_key

    created = load_or_create_signing_key(path)
    print(f"wrote {created.key_id} to {path}")
    return 0


def _cmd_retire_key(args: argparse.Namespace) -> int:
    """Print the ``old_verify_keys`` entry for a key that is being replaced."""
    import json
    import time

    key = SigningKey.from_line(Path(args.key_file).read_text())
    expired_ts = args.expired_ts if args.expired_ts is not None else int(time.time() * 1000)
    entry = {key.key_id: {"key": key.verify_key.public_base64, "expired_ts": expired_ts}}
    print(json.dumps(entry))
    return 0


def _cmd_migrate(_args: argparse.Namespace) -> int:
    from fast_chat_server.settings import Settings
    from fast_chat_server.storage import Database
    from fast_chat_server.storage.migrate import upgrade_database

    settings = Settings()  # server_name comes from the environment

    async def run() -> None:
        db = Database(settings.database_url)
        try:
            await upgrade_database(db)
        finally:
            await db.close()

    asyncio.run(run())
    print("database is up to date")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        import uvicorn
    except ImportError:
        print("uvicorn is required: pip install 'fast-chat-server[server]'", file=sys.stderr)
        return 1
    from fast_chat_server.app import MatrixServer
    from fast_chat_server.settings import Settings

    server = MatrixServer(Settings())
    # Long-polling /sync requests would otherwise hold up shutdown for up to their timeout.
    uvicorn.run(
        server.asgi_app,
        host=args.host,
        port=args.port,
        proxy_headers=True,
        timeout_graceful_shutdown=5,
    )
    return 0


def _read_password(args: argparse.Namespace, min_length: int) -> str:
    """From stdin with --password-stdin, otherwise asked for twice (never an argument:
    it would show in the shell history and the process list)."""
    import getpass

    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Password: ")
        if getpass.getpass("Password again: ") != password:
            raise SystemExit("The passwords don't match")
    if len(password) < min_length:
        raise SystemExit(f"The password must be at least {min_length} characters")
    return password


def _cmd_user(args: argparse.Namespace) -> int:
    from fast_chat_server.errors import MatrixError
    from fast_chat_server.services import passwords
    from fast_chat_server.services.auth import delete_all_sessions
    from fast_chat_server.settings import Settings
    from fast_chat_server.storage import Database
    from fast_chat_server.storage.migrate import upgrade_database
    from fast_chat_server.storage.models import User

    settings = Settings()
    try:
        user_id = passwords.user_id_for(args.username, settings.server_name)
    except MatrixError as exc:
        raise SystemExit(exc.error) from None
    if args.user_command in ("add", "passwd"):
        password_hash = passwords.hash_password(
            _read_password(args, settings.auth.password_min_length)
        )

    async def run() -> str:
        db = Database(settings.database_url)
        try:
            if settings.auto_migrate:
                await upgrade_database(db)
            async with db.write() as session:
                if args.user_command == "add":
                    await passwords.create_password_user(
                        session,
                        user_id,
                        password_hash,
                        display_name=args.display_name,
                        is_admin=args.admin,
                    )
                    return f"created {user_id}" + (" (server admin)" if args.admin else "")
                user = await session.get(User, user_id)
                if user is None:
                    raise MatrixError(404, "M_NOT_FOUND", f"No user {user_id}")
                if args.user_command == "passwd":
                    await passwords.set_password(session, user_id, password_hash)
                    if not args.keep_sessions:
                        await delete_all_sessions(session, user_id)
                    return f"changed the password of {user_id}" + (
                        "" if args.keep_sessions else " and signed them out everywhere"
                    )
                user.is_admin = args.user_command == "admin"
                return f"{user_id} is {'now' if user.is_admin else 'no longer'} a server admin"
        finally:
            await db.close()

    try:
        print(asyncio.run(run()))
    except MatrixError as exc:
        print(exc.error, file=sys.stderr)
        return 1
    if not settings.auth.password_login and args.user_command in ("add", "passwd"):
        print(
            "Note: password login is off; set FCS_AUTH__PASSWORD_LOGIN=true to use it.",
            file=sys.stderr,
        )
    return 0


def _cmd_media(args: argparse.Namespace) -> int:
    from fast_chat_server.settings import Settings

    settings = Settings()
    if args.media_command == "copy-from-local":
        return asyncio.run(_media_copy_from_local(settings, args))
    if args.media_command == "purge-remote":
        return asyncio.run(_media_purge_remote(settings, args))
    return asyncio.run(_media_check(settings, args))


async def _media_purge_remote(settings: Any, args: argparse.Namespace) -> int:
    from fast_chat_server.services.media import create_store
    from fast_chat_server.services.remote_media import DAY_MS, purge_remote_copies
    from fast_chat_server.storage import Database

    days = (
        settings.media.remote_cache_days if args.older_than_days is None else args.older_than_days
    )
    if days <= 0:
        print("nothing to do: media.remote_cache_days is 0 (keep forever)", file=sys.stderr)
        return 0
    db = Database(settings.database_url)
    store = create_store(settings.media)
    await store.start()
    try:
        result = await purge_remote_copies(db, store, int(days * DAY_MS))
    finally:
        await store.close()
        await db.close()
    print(
        f"removed {result['removed']} copies of other servers' media "
        f"({result['bytes']} bytes) not viewed for {days:g} days"
    )
    return 0


async def _media_copy_from_local(settings: Any, args: argparse.Namespace) -> int:
    """Copy every file of a local media directory into the configured store."""
    import shutil

    from fast_chat_server.core.ids import random_string
    from fast_chat_server.media_store import LocalStore
    from fast_chat_server.services.media import create_store

    if settings.media.backend == "local":
        print(
            "media.backend is local: set FCS_MEDIA__BACKEND (and the store's settings) "
            "to the store to copy into first",
            file=sys.stderr,
        )
        return 1
    source = LocalStore(Path(args.source) if args.source else settings.media.store_path)
    if not source.root.is_dir():
        print(f"{source.root} is not a directory", file=sys.stderr)
        return 1
    target = create_store(settings.media)
    await target.start()
    copied = skipped = 0
    try:
        async for key in source.list_keys():
            if not args.overwrite and await target.get(key) is not None:
                skipped += 1
                continue
            # put() may consume its file: hand it a copy, never the original.
            tmp = target.staging_dir / f"copy.{random_string(12)}.tmp"
            try:
                await asyncio.to_thread(shutil.copyfile, source.path(key), tmp)
                await target.put(key, tmp)
            finally:
                tmp.unlink(missing_ok=True)
            copied += 1
            if copied % 100 == 0:
                print(f"copied {copied} files...", file=sys.stderr)
    finally:
        await target.close()
    print(f"copied {copied} files to {target.name}, skipped {skipped} already there")
    return 0


async def _media_check(settings: Any, args: argparse.Namespace) -> int:
    """Compare the database's media rows with the files in the store."""
    from sqlalchemy import select

    from fast_chat_server.services.media import create_store, local_key
    from fast_chat_server.services.remote_media import remote_key
    from fast_chat_server.storage import Database
    from fast_chat_server.storage.models import Media, RemoteMedia

    db = Database(settings.database_url)
    store = create_store(settings.media)
    await store.start()
    try:
        async with db.read() as session:
            expected = {local_key(m) for m in (await session.scalars(select(Media.media_id)))}
            rows = await session.execute(select(RemoteMedia.origin, RemoteMedia.media_id))
            expected |= {remote_key(origin, media_id) for origin, media_id in rows}
        stored = {key async for key in store.list_keys()}
    finally:
        await store.close()
        await db.close()
    missing = sorted(expected - stored)
    unreferenced = sorted(stored - expected)
    print(f"{len(expected)} media rows, {len(stored)} files in the {store.name} store")
    for title, keys in (
        ("rows with no file (downloads are 404)", missing),
        ("files with no row (safe to delete)", unreferenced),
    ):
        if keys:
            print(f"{len(keys)} {title}:")
            for key in keys[: args.limit]:
                print(f"  {key}")
            if len(keys) > args.limit:
                print(f"  ... and {len(keys) - args.limit} more")
    if not missing and not unreferenced:
        print("everything matches")
    return 1 if missing else 0


def _cmd_mock_oidc(args: argparse.Namespace) -> int:
    try:
        import uvicorn
    except ImportError:
        print("uvicorn is required: pip install 'fast-chat-server[server]'", file=sys.stderr)
        return 1
    from fast_chat_server.testing.mock_oidc import create_mock_oidc_app

    issuer = args.issuer or f"http://{args.host}:{args.port}"
    app = create_mock_oidc_app(
        issuer,
        client_id=args.client_id,
        client_secret=args.client_secret,
        browser_url=args.browser_url,
    )
    print(f"mock GitLab OIDC issuer: {issuer} (client_id={args.client_id})", file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fcs", description="fast-chat-server")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("gen-key", help="generate an ed25519 signing key")
    gen.add_argument("-o", "--output", help="write to this file (mode 0600) instead of stdout")
    gen.set_defaults(func=_cmd_gen_key)

    retire = sub.add_parser(
        "retire-key",
        help="print the old_verify_keys entry (FCS_OLD_VERIFY_KEYS) for a key being replaced",
    )
    retire.add_argument("key_file", help="the signing key file being retired")
    retire.add_argument(
        "--expired-ts", type=int, help="when it stopped being used, in ms (default: now)"
    )
    retire.set_defaults(func=_cmd_retire_key)

    mig = sub.add_parser("migrate", help="apply database migrations")
    mig.set_defaults(func=_cmd_migrate)

    run = sub.add_parser("run", help="run a standalone server")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8008)
    run.set_defaults(func=_cmd_run)

    user = sub.add_parser("user", help="manage password users (auth.password_login)")
    user_sub = user.add_subparsers(dest="user_command", required=True)
    add = user_sub.add_parser("add", help="create a user with a password")
    add.add_argument("username", help="the user name (localpart), e.g. alice")
    add.add_argument("--display-name", help="default: the user name")
    add.add_argument("--admin", action="store_true", help="make them a server admin")
    passwd = user_sub.add_parser("passwd", help="set a user's password")
    passwd.add_argument("username")
    passwd.add_argument(
        "--keep-sessions", action="store_true", help="don't sign them out of their devices"
    )
    for command in (add, passwd):
        command.add_argument(
            "--password-stdin",
            action="store_true",
            help="read the password from the first line of stdin instead of asking",
        )
    promote = user_sub.add_parser("admin", help="make a user a server admin")
    promote.add_argument("username")
    demote = user_sub.add_parser("no-admin", help="remove a user's server admin rights")
    demote.add_argument("username")
    user.set_defaults(func=_cmd_user)

    media = sub.add_parser("media", help="maintain the media store")
    media_sub = media.add_subparsers(dest="media_command", required=True)
    copy = media_sub.add_parser(
        "copy-from-local",
        help="copy files from a local media directory into the configured store (e.g. S3)",
    )
    copy.add_argument("--source", help="the local directory (default: FCS_MEDIA__STORE_PATH)")
    copy.add_argument(
        "--overwrite", action="store_true", help="copy files the store already has, too"
    )
    check = media_sub.add_parser(
        "check", help="report media rows with no file, and files with no row"
    )
    check.add_argument("--limit", type=int, default=20, help="keys to list per problem")
    purge = media_sub.add_parser(
        "purge-remote",
        help="remove copies of other servers' media that nobody has viewed for a while",
    )
    purge.add_argument(
        "--older-than-days",
        type=float,
        help="default: FCS_MEDIA__REMOTE_CACHE_DAYS (30); quarantined copies are kept",
    )
    media.set_defaults(func=_cmd_media)

    mock = sub.add_parser("mock-oidc", help="run a fake GitLab OIDC provider (development only)")
    mock.add_argument("--host", default="127.0.0.1")
    mock.add_argument("--port", type=int, default=9000)
    mock.add_argument("--issuer", help="defaults to http://<host>:<port>")
    mock.add_argument("--browser-url", help="URL browsers use, if different from the issuer")
    mock.add_argument("--client-id", default="fcs")
    mock.add_argument("--client-secret", default="secret")
    mock.set_defaults(func=_cmd_mock_oidc)

    args = parser.parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
