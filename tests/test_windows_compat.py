"""Windows compatibility: POSIX-only ``os`` attributes may be absent.

``os.fchmod`` and ``os.geteuid`` do not exist on Windows Python, so
creating the owner-only database file and checking a mounted secret
file must work without them. Each test deletes the attribute and then
runs the real path end to end, as it would run on Windows.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from conftest import raises_code
from kitward import secrets
from kitward.errors import ValidationError
from kitward.private_file import create_private_file
from kitward.store import Store

NAME = "KITWARD_SENTRY_DSN"
DSN = "https://public@example.invalid/1"


def test_store_open_creates_database_without_fchmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "fchmod", raising=False)
    target = tmp_path / "kitward.db"
    with Store.open(target) as store:
        row = store.connection.execute("SELECT 1").fetchone()
        assert row is not None and row[0] == 1
    assert target.is_file()
    assert stat.S_IMODE(target.stat().st_mode) & 0o077 == 0


def test_create_private_file_without_fchmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "fchmod", raising=False)
    target = tmp_path / "private.db"
    create_private_file(target)
    assert target.is_file()
    assert stat.S_IMODE(target.stat().st_mode) & 0o077 == 0


@pytest.mark.skipif(not hasattr(os, "fchmod"), reason="needs POSIX fchmod")
def test_create_private_file_tightens_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "private.db"
    target.write_text("", encoding="utf-8")
    target.chmod(0o644)
    create_private_file(target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_secret_file_read_without_geteuid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mounted = tmp_path / "dsn"
    mounted.write_text(f"{DSN}\n", encoding="utf-8")
    mounted.chmod(0o600)
    monkeypatch.delattr(os, "geteuid", raising=False)
    value = secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(mounted)})
    assert value is not None and value.reveal() == DSN


def test_secret_file_mode_still_checked_without_geteuid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mounted = tmp_path / "dsn"
    mounted.write_text(f"{DSN}\n", encoding="utf-8")
    mounted.chmod(0o644)
    monkeypatch.delattr(os, "geteuid", raising=False)
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(mounted)})
