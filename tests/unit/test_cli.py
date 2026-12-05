from pathlib import Path

import pytest

from fast_chat_server.cli import main
from fast_chat_server.core.signing import SigningKey


def test_gen_key_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["gen-key"]) == 0
    SigningKey.from_line(capsys.readouterr().out)


def test_gen_key_file_refuses_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "s.key"
    assert main(["gen-key", "-o", str(path)]) == 0
    assert path.stat().st_mode & 0o777 == 0o600
    assert main(["gen-key", "-o", str(path)]) == 1


def test_migrate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FCS_SERVER_NAME", "x.example")
    monkeypatch.setenv("FCS_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    assert main(["migrate"]) == 0
    assert (tmp_path / "db.sqlite").exists()


def test_retire_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """#27: the printed entry is a valid old_verify_keys setting for the key."""
    import json

    from fast_chat_server.settings import Settings

    path = tmp_path / "old.key"
    assert main(["gen-key", "-o", str(path)]) == 0
    capsys.readouterr()
    key = SigningKey.from_line(path.read_text())
    assert main(["retire-key", str(path), "--expired-ts", "123"]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry == {key.key_id: {"key": key.verify_key.public_base64, "expired_ts": 123}}
    settings = Settings(server_name="x.example", old_verify_keys=entry)
    assert settings.old_verify_keys[key.key_id].expired_ts == 123
    with pytest.raises(ValueError, match="old_verify_keys"):
        Settings(server_name="x.example", old_verify_keys={"rsa:x": {"key": "a", "expired_ts": 1}})
