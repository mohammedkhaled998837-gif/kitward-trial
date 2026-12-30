"""The per-test database copy must match a database built from scratch."""

from __future__ import annotations

import os
import sqlite3
import stat

import pytest

from kitward.store import Store


def _schema_dump(connection: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
    ).fetchall()
    return [(row[0], row[1], row[2], row[3]) for row in rows]


def _migration_versions(connection: sqlite3.Connection) -> list[int]:
    rows = connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    return [int(row[0]) for row in rows]


def test_copy_schema_matches_fresh_database(store: Store) -> None:
    fresh = Store.open(":memory:")
    try:
        assert _schema_dump(store.connection) == _schema_dump(fresh.connection)
        assert _migration_versions(store.connection) == _migration_versions(fresh.connection)
        copied = store.connection.execute("PRAGMA foreign_keys").fetchone()[0]
        original = fresh.connection.execute("PRAGMA foreign_keys").fetchone()[0]
        assert copied == original == 1
    finally:
        fresh.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666")
def test_copy_is_a_real_owner_only_file(store: Store) -> None:
    assert store.path.is_file()
    assert store.path.stat().st_size > 0
    assert stat.S_IMODE(store.path.stat().st_mode) & 0o077 == 0


def test_copy_is_isolated_from_the_template(store: Store, template_store: Store) -> None:
    store.connection.execute("CREATE TABLE template_probe (value TEXT)")
    store.connection.execute("INSERT INTO template_probe VALUES ('x')")
    row = template_store.connection.execute(
        "SELECT name FROM sqlite_master WHERE name = 'template_probe'"
    ).fetchone()
    assert row is None
