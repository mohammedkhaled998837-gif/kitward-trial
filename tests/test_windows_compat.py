"""Windows compatibility, simulated on Linux.

``os.fchmod`` and ``os.geteuid`` do not exist on Windows Python, its
mode bits always read 0666, and it refuses fsync on a read-only
handle. Each test reproduces one of those facts and then runs the
real path end to end, as it would run on Windows.
"""

from __future__ import annotations

import os
import stat

try:
    import fcntl
except ImportError:  # Windows has no fcntl
    fcntl = None  # type: ignore[assignment]
from pathlib import Path

import pytest

from kitward import secrets
from kitward.backup import backup_database
from kitward.health_metrics_checks import health_check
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
    if os.name != "nt":  # Windows mode bits always read 0666
        assert stat.S_IMODE(target.stat().st_mode) & 0o077 == 0


def test_create_private_file_without_fchmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "fchmod", raising=False)
    target = tmp_path / "private.db"
    create_private_file(target)
    assert target.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) & 0o077 == 0


@pytest.mark.skipif(not hasattr(os, "fchmod"), reason="needs POSIX fchmod")
def test_create_private_file_tightens_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "private.db"
    target.write_text("", encoding="utf-8")
    target.chmod(0o644)
    create_private_file(target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_secret_file_read_without_geteuid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mounted = tmp_path / "dsn"
    mounted.write_text(f"{DSN}\n", encoding="utf-8")
    mounted.chmod(0o600)
    monkeypatch.delattr(os, "geteuid", raising=False)
    value = secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(mounted)})
    assert value is not None and value.reveal() == DSN


def test_secret_file_mode_not_checked_without_geteuid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows mode bits always read 0666, so without os.geteuid the
    # mode cannot be checked and must not refuse the secret.
    mounted = tmp_path / "dsn"
    mounted.write_text(f"{DSN}\n", encoding="utf-8")
    mounted.chmod(0o666)
    monkeypatch.delattr(os, "geteuid", raising=False)
    value = secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(mounted)})
    assert value is not None and value.reveal() == DSN


def test_health_not_degraded_by_mode_0666_without_geteuid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Store.open(tmp_path / "kitward.db") as store:
        store.path.chmod(0o666)
        monkeypatch.delattr(os, "geteuid", raising=False)
        report = health_check(store)
    assert report["status"] == "ok"
    assert report["reasons"] == []
    checks = {check["name"]: check for check in report["checks"]}
    assert checks["file_permissions"] == {
        "name": "file_permissions",
        "status": "ok",
        "detail": "file permissions not checked on this platform",
    }


@pytest.mark.skipif(os.name == "nt", reason="fcntl is POSIX; this simulates Windows on Linux")
def test_backup_fsync_never_on_read_only_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses fsync on a read-only handle with Errno 9, which
    # broke backup and restore outright; reproduce that refusal here.
    real_fsync = os.fsync

    def windows_fsync(descriptor: int) -> None:
        if fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
            raise OSError(9, "Bad file descriptor")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", windows_fsync)
    destination = tmp_path / "backups" / "kitward.bak"
    with Store.open(tmp_path / "kitward.db") as store:
        result = backup_database(store, destination)
    assert result["bytes"] == destination.stat().st_size > 0
    with Store.open(destination) as copy:
        assert copy.connection.execute("SELECT 1").fetchone() is not None
