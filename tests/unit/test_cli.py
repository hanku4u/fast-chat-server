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
