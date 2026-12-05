"""``fcs`` command line. Configuration comes from ``FCS_*`` environment variables."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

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

    settings = Settings()
    if settings.database_url.startswith("sqlite") and args.workers > 1:
        print("SQLite supports a single worker; use Postgres for --workers > 1", file=sys.stderr)
        return 1
    server = MatrixServer(settings)
    # Long-polling /sync requests would otherwise hold up shutdown for up to their timeout.
    uvicorn.run(
        server.asgi_app,
        host=args.host,
        port=args.port,
        proxy_headers=True,
        timeout_graceful_shutdown=5,
    )
    return 0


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
    run.add_argument("--workers", type=int, default=1, help=argparse.SUPPRESS)
    run.set_defaults(func=_cmd_run)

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
