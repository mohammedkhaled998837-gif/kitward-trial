"""Backup and restore: round trips, refusals and symlink handling.

Split from test_reports_io.py; the seeded fixture and its world stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from conftest import raises_code
from kitward.backup import backup_database, restore_database
from kitward.errors import EnvironmentError_
from kitward.store import Store
from kitward.transfer_io import export_records
from test_reports_io import NOW, seeded

__all__ = ["seeded"]


def _restore_refused(source: Path, tmp_path: Path) -> None:
    destination = tmp_path / "restored.db"
    with raises_code(EnvironmentError_, "bad_backup"):
        restore_database(source, destination)
    assert not destination.exists()


def test_backup_and_restore_round_trip(seeded: Store, tmp_path: Path) -> None:
    backup = tmp_path / "backups" / "kitward.bak"
    result = backup_database(seeded, backup)
    assert result["path"] == str(backup)
    assert result["bytes"] == backup.stat().st_size > 0
    if os.name != "nt":  # Windows mode bits always read 0666
        assert stat.S_IMODE(os.stat(backup).st_mode) == 0o600
    with Store.open(backup) as copy:
        assert len(export_records(copy, "assets")) == 5

    with raises_code(EnvironmentError_, "backup_exists"):
        backup_database(seeded, backup)
    assert backup_database(seeded, backup, overwrite=True)["bytes"] > 0
    with raises_code(EnvironmentError_, "bad_destination"):
        backup_database(seeded, seeded.path, overwrite=True)

    restored = tmp_path / "restored.db"
    result = restore_database(backup, restored)
    assert result["schema_version"] >= 3
    assert result["bytes"] == restored.stat().st_size > 0
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(restored).st_mode) == 0o600
    with Store.open(restored) as copy:
        assert [row["code"] for row in export_records(copy, "depots")] == ["NORTH", "SOUTH"]
    with raises_code(EnvironmentError_, "destination_exists"):
        restore_database(backup, restored)
    assert restore_database(backup, restored, overwrite=True)["schema_version"] >= 3


def test_restore_overwrite_drops_stale_wal_sidecars(tmp_path: Path) -> None:
    # A crashed database leaves its -wal/-shm beside it. Restoring over
    # it must not leave those sidecars for SQLite to replay over the
    # restored copy, resurrecting the old database.
    with Store.open(tmp_path / "src.db") as source:
        source.connection.execute(
            "INSERT INTO depots(code, name, created_at) VALUES ('SRC', 'Src', ?)", (NOW,)
        )
        source.connection.commit()
        backup_database(source, tmp_path / "kitward.bak")
    destination = tmp_path / "dst.db"
    with Store.open(destination) as old:
        old.connection.execute(
            "INSERT INTO depots(code, name, created_at) VALUES ('OLD', 'Old', ?)", (NOW,)
        )
        old.connection.commit()
        stale_wal = Path(f"{destination}-wal").read_bytes()
        stale_shm = Path(f"{destination}-shm").read_bytes()
    Path(f"{destination}-wal").write_bytes(stale_wal)
    Path(f"{destination}-shm").write_bytes(stale_shm)

    restore_database(tmp_path / "kitward.bak", destination, overwrite=True)

    assert not Path(f"{destination}-wal").exists()
    assert not Path(f"{destination}-shm").exists()
    with Store.open(destination) as restored:
        codes = [row[0] for row in restored.connection.execute("SELECT code FROM depots")]
    assert codes == ["SRC"]


def test_restore_refuses_bad_sources(tmp_path: Path) -> None:
    destination = tmp_path / "restored.db"
    with raises_code(EnvironmentError_, "bad_backup"):
        restore_database(tmp_path / "missing.bak", destination)

    text_file = tmp_path / "notes.bak"
    text_file.write_text("not a database", encoding="utf-8")
    with raises_code(EnvironmentError_, "bad_backup"):
        restore_database(text_file, destination)

    no_schema = tmp_path / "other.db"
    connection = sqlite3.connect(no_schema)
    connection.execute("CREATE TABLE unrelated (id INTEGER)")
    connection.commit()
    connection.close()
    with raises_code(EnvironmentError_, "bad_backup"):
        restore_database(no_schema, destination)

    future = tmp_path / "future.db"
    connection = sqlite3.connect(future)
    connection.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)"
    )
    connection.execute("INSERT INTO schema_migrations VALUES (999, '2026-01-01T00:00:00Z')")
    connection.commit()
    connection.close()
    with raises_code(EnvironmentError_, "bad_backup"):
        restore_database(future, destination)
    assert not destination.exists()


def test_restore_refuses_schema_claim_without_tables(tmp_path: Path) -> None:
    hollow = tmp_path / "hollow.db"
    connection = sqlite3.connect(hollow)
    connection.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)"
    )
    connection.execute("INSERT INTO schema_migrations VALUES (1, '2026-01-01T00:00:00Z')")
    connection.commit()
    connection.close()
    _restore_refused(hollow, tmp_path)


def test_restore_refuses_foreign_key_violations(seeded: Store, tmp_path: Path) -> None:
    backup = tmp_path / "kitward.bak"
    backup_database(seeded, backup)
    connection = sqlite3.connect(backup)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, created_at) "
        "VALUES ('ORPHAN', 'Orphan', 999, 999, 100, 100, 100, ?)",
        (NOW,),
    )
    connection.commit()
    connection.close()
    _restore_refused(backup, tmp_path)


def test_backup_restore_symlink_destinations(seeded: Store, tmp_path: Path) -> None:
    backup = tmp_path / "kitward.bak"
    backup_database(seeded, backup)
    # A symlink onto the live database is still the live database.
    live_link = tmp_path / "live.db"
    live_link.symlink_to(seeded.path)
    with raises_code(EnvironmentError_, "bad_destination"):
        backup_database(seeded, live_link, overwrite=True)
    # Restoring onto a symlink to the source would destroy the source.
    source_link = tmp_path / "source.db"
    source_link.symlink_to(backup)
    with raises_code(EnvironmentError_, "bad_destination"):
        restore_database(backup, source_link, overwrite=True)
    # Overwriting a symlink replaces the link, never its target.
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    link = tmp_path / "restored.db"
    link.symlink_to(victim)
    with raises_code(EnvironmentError_, "destination_exists"):
        restore_database(backup, link)
    restore_database(backup, link, overwrite=True)
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert not link.is_symlink()
    # A dangling symlink still counts as an existing destination.
    dangling = tmp_path / "dangling.bak"
    dangling.symlink_to(tmp_path / "nowhere.bak")
    with raises_code(EnvironmentError_, "backup_exists"):
        backup_database(seeded, dangling)
    assert dangling.is_symlink()


def test_restore_refuses_hollow_schema_and_extra_objects(seeded: Store, tmp_path: Path) -> None:
    backup = tmp_path / "kitward.bak"
    backup_database(seeded, backup)
    connection = sqlite3.connect(backup)
    tables = [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    versions = [int(row[0]) for row in connection.execute("SELECT version FROM schema_migrations")]
    connection.close()

    hollow = tmp_path / "hollow.db"
    connection = sqlite3.connect(hollow)
    for table in tables:
        if table == "schema_migrations":
            connection.execute(
                "CREATE TABLE schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
        else:
            connection.execute(f'CREATE TABLE "{table}" (x)')
    connection.executemany(
        "INSERT INTO schema_migrations VALUES (?, ?)", [(version, NOW) for version in versions]
    )
    connection.commit()
    connection.close()
    _restore_refused(hollow, tmp_path)

    connection = sqlite3.connect(backup)
    connection.execute("CREATE TABLE evil (x)")
    connection.execute("CREATE TRIGGER evil_trigger AFTER INSERT ON evil BEGIN SELECT 1; END")
    connection.commit()
    connection.close()
    _restore_refused(backup, tmp_path)


def test_restore_refuses_redefined_schema_objects(seeded: Store, tmp_path: Path) -> None:
    # Same tables, columns and index names, but the unique partial index
    # is quietly redefined as a plain index: the schema a version claims
    # is not the schema the file carries.
    backup = tmp_path / "kitward.bak"
    backup_database(seeded, backup)
    connection = sqlite3.connect(backup)
    connection.execute("DROP INDEX idx_service_plans_active_name")
    connection.execute(
        "CREATE INDEX idx_service_plans_active_name ON service_plans(asset_id, name)"
    )
    connection.commit()
    connection.close()
    _restore_refused(backup, tmp_path)


def test_backup_restore_absurd_inputs_are_typed(seeded: Store, tmp_path: Path) -> None:
    backup = tmp_path / "kitward.bak"
    backup_database(seeded, backup)
    destination = tmp_path / "restored.db"
    for bad in (None, 10**5000, b"bytes.db"):
        with pytest.raises(EnvironmentError_):
            backup_database(seeded, bad)  # type: ignore[arg-type]
        with pytest.raises(EnvironmentError_):
            restore_database(bad, destination)  # type: ignore[arg-type]
        with pytest.raises(EnvironmentError_):
            restore_database(backup, bad)  # type: ignore[arg-type]
    assert not destination.exists()
    # A truthy non-bool overwrite must never silently replace a file.
    with pytest.raises(EnvironmentError_):
        backup_database(seeded, backup, overwrite="false")  # type: ignore[arg-type]
    with pytest.raises(EnvironmentError_):
        restore_database(backup, backup, overwrite=1)  # type: ignore[arg-type]
