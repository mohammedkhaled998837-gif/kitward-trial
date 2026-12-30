from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest

from kitward import store as store_module
from kitward.errors import EnvironmentError_, ValidationError
from kitward.store import Store


@pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666")
def test_open_creates_owner_only_database_and_migrates(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "kitward.db"
    with Store.open(path) as store:
        assert store.integrity_check() == "ok"
        tables = {
            row["name"]
            for row in store.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"depots", "assets", "reservations", "rentals", "audit_log"} <= tables
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_transaction_rolls_back_every_row_on_failure(store: Store) -> None:
    with pytest.raises(RuntimeError), store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('A', 'Alpha', '2026-01-01T00:00:00Z')"
        )
        raise RuntimeError("boom")
    assert store.fetch_all("SELECT * FROM depots") == []


def test_nested_transaction_joins_outer(store: Store) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('A', 'Alpha', '2026-01-01T00:00:00Z')"
        )
        with store.transaction() as inner:
            inner.execute(
                "INSERT INTO depots(code, name, created_at) "
                "VALUES ('B', 'Beta', '2026-01-01T00:00:00Z')"
            )
    assert [row["code"] for row in store.fetch_all("SELECT code FROM depots ORDER BY id")] == [
        "A",
        "B",
    ]


def test_audit_requires_actor(store: Store) -> None:
    with store.transaction(), pytest.raises(Exception) as raised:
        store.audit("  ", "create", "depot", 1)
    assert "actor" in str(raised.value)


def test_open_refuses_non_path_values_typed() -> None:
    for value in (None, 123, b"kitward.db", 10**5000):
        with pytest.raises(EnvironmentError_) as raised:
            Store.open(value)  # type: ignore[arg-type]
        assert raised.value.code == "db_open"
        assert raised.value.exit_status == 2
        assert len(str(raised.value)) < 200


@pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666")
def test_open_tightens_loose_existing_database_permissions(tmp_path: Path) -> None:
    path = tmp_path / "kitward.db"
    with Store.open(path):
        pass
    path.chmod(0o644)
    with Store.open(path) as store:
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO depots(code, name, created_at) "
                "VALUES ('A', 'Alpha', '2026-01-01T00:00:00Z')"
            )
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        wal = Path(f"{path}-wal")
        if wal.exists():
            assert stat.S_IMODE(os.stat(wal).st_mode) == 0o600


def test_open_refuses_migration_gap_without_reapplying(tmp_path: Path) -> None:
    path = tmp_path / "kitward.db"
    with Store.open(path):
        pass
    raw = sqlite3.connect(path)
    raw.execute("DELETE FROM schema_migrations WHERE version = 2")
    raw.execute("DROP TABLE waitlist_entries")
    raw.execute("DROP TABLE notifications")
    raw.commit()
    raw.close()
    with pytest.raises(EnvironmentError_) as raised:
        Store.open(path)
    assert raised.value.code == "db_schema"
    raw = sqlite3.connect(path)
    tables = {row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    raw.close()
    assert "waitlist_entries" not in tables


def test_open_refuses_malformed_or_unknown_migration_versions(tmp_path: Path) -> None:
    cases: list[Any] = ["abc", None, 1.5, 0, -1]
    for index, version in enumerate(cases):
        path = tmp_path / f"bad-{index}.db"
        raw = sqlite3.connect(path)
        raw.execute("CREATE TABLE schema_migrations (version, applied_at)")
        raw.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (version, "2026-01-01T00:00:00Z"),
        )
        raw.commit()
        raw.close()
        with pytest.raises(EnvironmentError_) as raised:
            Store.open(path)
        assert raised.value.code == "db_schema"


def test_migration_with_trigger_and_semicolon_literal_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = """
        CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL DEFAULT 'a;b');
        CREATE TABLE note_log (body TEXT NOT NULL);
        CREATE TRIGGER notes_logged AFTER INSERT ON notes BEGIN
            INSERT INTO note_log(body) VALUES ('saw;' || NEW.body);
            UPDATE notes SET body = body WHERE id = NEW.id;
        END;
        INSERT INTO notes(body) VALUES ('x;y');
        """
    monkeypatch.setattr(store_module, "MIGRATIONS", ((1, script),))
    path = tmp_path / "kitward.db"
    with Store.open(path) as store:
        assert store.fetch_all("SELECT body FROM notes") == [{"body": "x;y"}]
        assert store.fetch_all("SELECT body FROM note_log") == [{"body": "saw;x;y"}]
        versions = store.fetch_all("SELECT version FROM schema_migrations")
        assert versions == [{"version": 1}]


def test_failed_migration_rolls_back_whole_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = """
        CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL DEFAULT 'a;b');
        INSERT INTO missing_table VALUES (1);
        """
    monkeypatch.setattr(store_module, "MIGRATIONS", ((1, script),))
    path = tmp_path / "kitward.db"
    with pytest.raises(EnvironmentError_) as raised:
        Store.open(path)
    assert raised.value.code == "db_schema"
    raw = sqlite3.connect(path)
    tables = {row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    versions = list(raw.execute("SELECT version FROM schema_migrations"))
    raw.close()
    assert "notes" not in tables
    assert versions == []


def test_failed_open_closes_the_connection(tmp_path: Path) -> None:
    if not Path("/proc/self/fd").exists():
        pytest.skip("needs /proc to count open descriptors")
    path = tmp_path / "kitward.db"
    with Store.open(path):
        pass
    raw = sqlite3.connect(path)
    raw.execute(
        "INSERT INTO schema_migrations(version, applied_at) VALUES (999, '2026-01-01T00:00:00Z')"
    )
    raw.commit()
    raw.close()
    before = len(os.listdir("/proc/self/fd"))
    try:
        Store.open(path)
    except EnvironmentError_ as error:
        assert error.code == "db_schema"
    else:  # pragma: no cover - the open above must refuse
        raise AssertionError("newer schema opened")
    assert len(os.listdir("/proc/self/fd")) == before


def test_nested_transaction_failure_rolls_back_only_the_inner_work(
    store: Store,
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('A', 'Alpha', '2026-01-01T00:00:00Z')"
        )
        with pytest.raises(RuntimeError), store.transaction() as inner:
            inner.execute(
                "INSERT INTO depots(code, name, created_at) "
                "VALUES ('B', 'Beta', '2026-01-01T00:00:00Z')"
            )
            raise RuntimeError("boom")
        conn.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('C', 'Gamma', '2026-01-01T00:00:00Z')"
        )
    assert [row["code"] for row in store.fetch_all("SELECT code FROM depots ORDER BY id")] == [
        "A",
        "C",
    ]


def test_audit_outside_a_transaction_is_refused(store: Store) -> None:
    with pytest.raises(ValidationError) as raised:
        store.audit("tester", "create", "depot", 1)
    assert raised.value.code == "audit_outside_transaction"
    assert store.fetch_all("SELECT * FROM audit_log") == []


def test_audit_refuses_hostile_parameters_typed(store: Store) -> None:
    attempts: list[tuple[Any, Any, Any, Any]] = [
        ("tester", None, "depot", 1),
        ("tester", "create", 123, 1),
        ("tester", "create", "depot", 10**5000),
        ("tester", "create", "depot", True),
        ("tester", "create", "depot", 1.5),
        ("tester", "create", "depot", 1, b"bytes"),
    ]
    with store.transaction():
        for attempt in attempts:
            with pytest.raises(ValidationError):
                store.audit(*attempt)
    assert store.fetch_all("SELECT * FROM audit_log") == []


def test_locked_database_begin_is_typed_and_store_recovers(tmp_path: Path) -> None:
    path = tmp_path / "kitward.db"
    with Store.open(path) as first, Store.open(path) as second:
        second.connection.execute("PRAGMA busy_timeout = 0")
        with first.transaction():
            with pytest.raises(EnvironmentError_) as raised, second.transaction():
                pass
            assert raised.value.code == "db_locked"
        with second.transaction() as conn:
            conn.execute(
                "INSERT INTO depots(code, name, created_at) "
                "VALUES ('A', 'Alpha', '2026-01-01T00:00:00Z')"
            )
    with Store.open(path) as reopened:
        assert [row["code"] for row in reopened.fetch_all("SELECT code FROM depots")] == ["A"]


def test_commit_failure_is_typed_and_store_recovers(store: Store) -> None:
    with pytest.raises(EnvironmentError_), store.transaction() as conn:
        conn.execute("PRAGMA defer_foreign_keys = ON")
        conn.execute(
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, created_at) "
            "VALUES ('X', 'Broken', 999, 999, 100, 0, 0, '2026-01-01T00:00:00Z')"
        )
    assert store.fetch_all("SELECT * FROM assets") == []
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('A', 'Alpha', '2026-01-01T00:00:00Z')"
        )
    assert [row["code"] for row in store.fetch_all("SELECT code FROM depots")] == ["A"]


def test_manual_commit_inside_transaction_does_not_mask_outcome(
    store: Store,
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('A', 'Alpha', '2026-01-01T00:00:00Z')"
        )
        conn.execute("COMMIT")
    with pytest.raises(RuntimeError, match="boom"), store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('B', 'Beta', '2026-01-01T00:00:00Z')"
        )
        conn.execute("COMMIT")
        raise RuntimeError("boom")
    assert [row["code"] for row in store.fetch_all("SELECT code FROM depots ORDER BY id")] == [
        "A",
        "B",
    ]
