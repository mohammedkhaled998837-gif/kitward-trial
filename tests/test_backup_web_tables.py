"""Shop setup and import history survive backup and restore.

The counter screen keeps its setup in ``shop_settings`` and its
already-imported file guard in ``import_files``. Those tables are part
of the database, so a backup taken from the screen or the command line
must carry them, and a restore must accept them back instead of
refusing the file or stripping the tables out of the copy.
"""

from __future__ import annotations

from pathlib import Path

from kitward.backup import backup_database, restore_database
from kitward.store import Store
from kitward.webui import ensure_tables, shop_settings


def _seed_screen_tables(store: Store) -> None:
    ensure_tables(store)
    store.connection.execute(
        "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, "
        "terms_days, updated_at) VALUES (1, 'Corner Hire', 'Africa/Cairo', "
        "'EGP', 14, 30, '2026-12-29T00:00:00Z')"
    )
    store.connection.execute(
        "INSERT INTO import_files(kind, sha256, reference, created_count, actor, "
        "imported_at) VALUES ('customers', 'abc123', 'IMP-1', 2, 'counter', "
        "'2026-12-29T00:00:00Z')"
    )
    store.connection.commit()


def test_screen_tables_round_trip_through_backup_and_restore(tmp_path: Path) -> None:
    live = tmp_path / "kitward.db"
    with Store.open(live) as store:
        _seed_screen_tables(store)
        backup = tmp_path / "backup.db"
        backup_database(store, backup)

    restored = tmp_path / "restored.db"
    restore_database(backup, restored)

    with Store.open(restored) as store:
        settings = shop_settings(store)
        assert settings is not None
        assert settings["name"] == "Corner Hire"
        assert settings["currency"] == "EGP"
        row = store.fetch_one("SELECT reference FROM import_files WHERE sha256 = 'abc123'")
        assert row is not None
        assert row["reference"] == "IMP-1"


def test_backup_of_screen_touched_database_restores_twice(tmp_path: Path) -> None:
    """A restored copy can be backed up and restored again unchanged."""
    live = tmp_path / "kitward.db"
    with Store.open(live) as store:
        _seed_screen_tables(store)
        first = tmp_path / "first.db"
        backup_database(store, first)

    restored = tmp_path / "restored.db"
    restore_database(first, restored)
    with Store.open(restored) as store:
        second = tmp_path / "second.db"
        backup_database(store, second)

    again = tmp_path / "again.db"
    restore_database(second, again)
    with Store.open(again) as store:
        settings = shop_settings(store)
        assert settings is not None
        assert settings["name"] == "Corner Hire"
