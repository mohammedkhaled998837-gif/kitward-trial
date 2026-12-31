"""Property laws for backup and restore, against exact database models."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import contextlib
import hashlib
import os
import random
import shutil
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest

from conftest import assert_refusals, raises_code
from kitward.backup import backup_database, restore_database
from kitward.errors import EnvironmentError_
from kitward.store import MIGRATIONS, Store

NOW = "2026-01-01T00:00:00Z"
CURRENT = max(version for version, _ in MIGRATIONS)
HOSTILE = ["=formula", "O'Brien", 'comma,quote"', "line\nbreak", "café ☃", " pad ", ""]


def _snapshot(path: Path) -> tuple[Any, ...]:
    """Every schema object and table row, values and storage types intact."""
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        objects = connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        tables = [str(row[1]) for row in objects if row[0] == "table"]
        rows = tuple(
            (table, connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall())  # noqa: S608
            for table in tables
        )
        names = ("user_version", "application_id", "page_size", "encoding")
        pragmas = tuple(connection.execute(f"PRAGMA {name}").fetchone() for name in names)
        return objects, rows, pragmas
    finally:
        connection.close()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def _seed_random(store: Store) -> dict[str, int]:
    """A seeded world across the core tables, inserted out of id order."""
    rng = random.Random(20261226)
    counts = {"customers": 60, "assets": 45, "rentals": 40, "charges": 120, "payments": 90}
    pick = rng.choice
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO depots(id, code, name, created_at) VALUES (?, ?, ?, ?)",
            [(2, "SOUTH", "South", NOW), (1, "NORTH", "North", NOW)],
        )
        conn.executemany(
            "INSERT INTO categories(id, code, name, created_at) VALUES (?, ?, ?, ?)",
            [(2, "POWER", "Power", NOW), (1, "TOOL", "Tools", NOW)],
        )
        ids = list(range(1, counts["customers"] + 1))
        customers = list(
            zip(
                ids,
                [f"CUST-{n:03d}" for n in ids],
                [pick(HOSTILE) + str(n) for n in ids],
                [pick(["", "a@example.com", HOSTILE[n % 7]]) for n in ids],
                [pick([0, 1, 999, 2**63 - 1]) for _ in ids],
                [n % 7 == 0 for n in ids],
                [NOW] * len(ids),
                strict=True,
            )
        )
        rng.shuffle(customers)
        conn.executemany(
            "INSERT INTO customers(id, code, name, contact, credit_limit_cents, blocked, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            customers,
        )
        ids = list(range(1, counts["assets"] + 1))
        assets = list(
            zip(
                ids,
                [f"ASSET-{n:03d}" for n in ids],
                [pick(HOSTILE) for _ in ids],
                [1 + n % 2 for n in ids],
                [1 + (n // 3) % 2 for n in ids],
                ["" if n % 5 else f"SN-{n}" for n in ids],
                [pick([0, 1, 4500, 999999]) for _ in ids],
                [pick([0, 5000, 40000]) for _ in ids],
                [pick([0, 90000, 2**62]) for _ in ids],
                [NOW] * len(ids),
                strict=True,
            )
        )
        rng.shuffle(assets)
        conn.executemany(
            "INSERT INTO assets(id, code, name, category_id, depot_id, serial, "
            "daily_rate_cents, deposit_cents, replacement_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            assets,
        )
        ids = list(range(1, counts["rentals"] + 1))
        conn.executemany(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)",
            [(n, 1 + rng.randrange(60), NOW, "2026-01-08T00:00:00Z", NOW) for n in ids],
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, ?, 5000)",
            [(n, 1 + rng.randrange(45), 1000 + n) for n in ids],
        )
        conn.executemany(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, "
            "'returned', 5000, ?)",
            [(n, n, NOW, "2026-01-08T00:00:00Z", "2026-01-07T00:00:00Z", NOW) for n in ids],
        )
        ids = list(range(1, counts["charges"] + 1))
        conn.executemany(
            "INSERT INTO charges(id, rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            list(
                zip(
                    ids,
                    [1 + rng.randrange(40) for _ in ids],
                    [
                        pick(["rental", "late", "damage", "cleaning", "delivery", "other"])
                        for _ in ids
                    ],
                    [pick([-(2**62), -1, 0, 1, 999, 123456]) for _ in ids],
                    [pick(HOSTILE) for _ in ids],
                    [NOW] * len(ids),
                    strict=True,
                )
            ),
        )
        ids = list(range(1, counts["payments"] + 1))
        conn.executemany(
            "INSERT INTO payments(id, customer_id, rental_id, kind, amount_cents, note, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            list(
                zip(
                    ids,
                    [1 + rng.randrange(60) for _ in ids],
                    [None if n % 6 == 0 else 1 + rng.randrange(40) for n in ids],
                    [pick(["payment", "refund", "writeoff", "deposit"]) for _ in ids],
                    [pick([1, 777, 50000, 2**62]) for _ in ids],
                    [pick(HOSTILE) for _ in ids],
                    [NOW] * len(ids),
                    strict=True,
                )
            ),
        )
        conn.executemany(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, 'create', 'customer', ?, ?, ?)",
            [(f"actor-{n % 3}", n, pick(HOSTILE), NOW) for n in range(30)],
        )
    return counts


def _prefix_database(path: Path, version: int) -> None:
    """A genuine database at one migration prefix, with one depot row."""
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        for migration, script in MIGRATIONS:
            if migration <= version:
                connection.executescript(script)
                connection.execute("INSERT INTO schema_migrations VALUES (?, ?)", (migration, NOW))
        connection.execute(
            "INSERT INTO depots(id, code, name, created_at) VALUES (1, 'NORTH', 'North', ?)", (NOW,)
        )
        connection.commit()
    finally:
        connection.close()


def _mutated(source: Path, destination: Path, *statements: str) -> Path:
    shutil.copyfile(source, destination)
    connection = sqlite3.connect(destination)
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    finally:
        connection.close()
    return destination


def test_seeded_round_trip_is_exact_and_isolated(store: Store, tmp_path: Path) -> None:
    counts = _seed_random(store)
    store.connection.execute("PRAGMA user_version = 123")
    store.connection.execute("PRAGMA application_id = 456")
    with store.transaction() as conn:
        conn.execute("DELETE FROM audit_log WHERE id > 20")  # freelist; odd types copy exactly

        conn.execute(
            "INSERT INTO depots(id, code, name, created_at) VALUES (3, ?, ?, ?)",
            (sqlite3.Binary(b"\x00\xff"), 1.5, NOW),
        )
        conn.execute(
            "UPDATE schema_migrations SET applied_at = ? WHERE version = 1",
            (sqlite3.Binary(b"zz"),),
        )
    before = _snapshot(store.path)
    assert len(dict(before[1])["customers"]) == counts["customers"]
    backup = tmp_path / "nested" / "world.bak"
    result = backup_database(store, backup)
    assert result == {"path": str(backup), "bytes": backup.stat().st_size}
    assert result["bytes"] > 0
    if os.name != "nt":  # Windows mode bits always read 0666
        assert _mode(backup) == 0o600
    assert _snapshot(backup) == before
    assert [entry.name for entry in backup.parent.iterdir()] == ["world.bak"]
    backup_digest = _digest(backup)
    with store.transaction() as conn:  # later live writes cannot reach it
        conn.execute("UPDATE customers SET name = 'changed' WHERE id = 1")
        conn.execute("DELETE FROM charges WHERE id = 1")
    assert _digest(backup) == backup_digest
    assert _snapshot(backup) == before
    restored = tmp_path / "restored.db"
    result = restore_database(backup, restored)
    expected = {"path": str(restored), "bytes": restored.stat().st_size, "schema_version": CURRENT}
    assert result == expected
    if os.name != "nt":
        assert _mode(restored) == 0o600
    assert _snapshot(restored) == before
    assert _digest(backup) == backup_digest  # restore never writes its source
    with Store.open(restored) as copy:
        assert copy.integrity_check() == "ok"
        assert len(copy.fetch_all("SELECT id FROM charges")) == counts["charges"]
        assert len(copy.fetch_all("SELECT id FROM payments")) == counts["payments"]


def test_schema_prefixes_restore_and_migrate(tmp_path: Path) -> None:
    for version in (1, 2, CURRENT - 1, CURRENT):
        source = tmp_path / f"v{version}.db"
        _prefix_database(source, version)
        restored = tmp_path / f"v{version}-restored.db"
        assert restore_database(source, restored)["schema_version"] == version
        assert _snapshot(restored) == _snapshot(source)
        with Store.open(restored) as opened:
            rows = opened.fetch_all("SELECT version FROM schema_migrations ORDER BY version")
            assert [row["version"] for row in rows] == list(range(1, CURRENT + 1))
            assert opened.fetch_all("SELECT code FROM depots") == [{"code": "NORTH"}]


def test_version_claims_are_exact(store: Store, tmp_path: Path) -> None:
    backup = tmp_path / "world.bak"
    backup_database(store, backup)
    destination = tmp_path / "restored.db"
    destination.write_bytes(b"sentinel")
    mutations = {
        "gap": ("DELETE FROM schema_migrations WHERE version = 2",),
        "future": (f"INSERT INTO schema_migrations VALUES ({CURRENT + 1}, 'x')",),  # noqa: S608
        "zero": ("DELETE FROM schema_migrations", "INSERT INTO schema_migrations VALUES (0, 'x')"),
        "negative": (
            "DELETE FROM schema_migrations",
            "INSERT INTO schema_migrations VALUES (-1, 'x')",
        ),
        "empty": ("DELETE FROM schema_migrations",),
    }
    for label, statements in mutations.items():
        source = _mutated(backup, tmp_path / f"{label}.db", *statements)
        with raises_code(EnvironmentError_, "bad_backup"):
            restore_database(source, destination, overwrite=True)
        assert destination.read_bytes() == b"sentinel", label
    # A redefined migrations table can hold non-integer versions.
    for label, value in (("text", "'1'"), ("float", "1.5"), ("null", "NULL"), ("blob", "x'31'")):
        source = tmp_path / f"version-{label}.db"
        connection = sqlite3.connect(source)
        connection.execute("CREATE TABLE schema_migrations (version, applied_at)")
        connection.execute(f"INSERT INTO schema_migrations VALUES ({value}, 'x')")  # noqa: S608
        connection.commit()
        connection.close()
        with raises_code(EnvironmentError_, "bad_backup"):
            restore_database(source, destination, overwrite=True)
        assert destination.read_bytes() == b"sentinel", label


def test_schema_shape_must_match_the_claim_exactly(store: Store, tmp_path: Path) -> None:
    _seed_random(store)
    backup = tmp_path / "world.bak"
    backup_database(store, backup)
    destination = tmp_path / "restored.db"
    destination.write_bytes(b"sentinel")
    mutations = {
        "extra-table": ("CREATE TABLE evil (x)",),
        "extra-view": ("CREATE VIEW evil AS SELECT id FROM depots",),
        "extra-trigger": ("CREATE TRIGGER evil AFTER INSERT ON depots BEGIN SELECT 1; END",),
        "extra-index": ("CREATE INDEX evil ON depots(name)",),
        "missing-index": ("DROP INDEX idx_operators_active_role",),
        "missing-table": ("DROP TABLE meter_readings",),
        "renamed-column": ("ALTER TABLE depots RENAME COLUMN name TO label",),
        "added-column": ("ALTER TABLE depots ADD COLUMN extra TEXT",),
        "plain-unique-index": (
            "DROP INDEX idx_service_plans_active_name",
            "CREATE INDEX idx_service_plans_active_name ON service_plans(asset_id, name)",
        ),
        "fk-violation": (
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, created_at) "
            "VALUES ('ORPHAN', 'Orphan', 999, 999, 1, 1, 1, 'x')",
        ),
    }
    for label, statements in mutations.items():
        source = _mutated(backup, tmp_path / f"{label}.db", *statements)
        with raises_code(EnvironmentError_, "bad_backup"):
            restore_database(source, destination, overwrite=True)
        assert destination.read_bytes() == b"sentinel", label
    # Whitespace in a stored definition is formatting, not schema
    # (backup.py _schema_shape): the same index respaced is the same
    # shape and restores, while every real difference above refuses.
    respaced = _mutated(
        backup,
        tmp_path / "respaced-index.db",
        "DROP INDEX idx_operators_active_role",
        "CREATE INDEX idx_operators_active_role ON operators ( active , role , code )",
    )
    restore_database(respaced, destination, overwrite=True)
    assert destination.read_bytes() != b"sentinel"
    assert [name for name in tmp_path.iterdir() if name.suffix == ".tmp"] == []


def test_corrupt_sources_refuse_and_touch_nothing(store: Store, tmp_path: Path) -> None:
    _seed_random(store)
    backup = tmp_path / "world.bak"
    backup_database(store, backup)
    raw = backup.read_bytes()
    rng = random.Random(7)
    variants: dict[str, bytes] = {
        "empty": b"",
        "text": b"not a database at all",
        "header-only": raw[:100],
        "truncated": raw[: len(raw) // 2],
        "random": bytes(rng.randrange(256) for _ in range(8192)),
        "zeroed-header": b"\0" * 100 + raw[100:],
    }
    destination = tmp_path / "restored.db"
    destination.write_bytes(b"sentinel")
    for label, payload in variants.items():
        source = tmp_path / f"{label}.bak"
        source.write_bytes(payload)
        with raises_code(EnvironmentError_, "bad_backup"):
            restore_database(source, destination, overwrite=True)
        assert destination.read_bytes() == b"sentinel", label
        assert source.read_bytes() == payload, label
    dangling = tmp_path / "dangling.bak"
    dangling.symlink_to(tmp_path / "nowhere.bak")
    for source in (tmp_path / "missing.bak", tmp_path, dangling):
        with raises_code(EnvironmentError_, "bad_backup"):
            restore_database(source, destination, overwrite=True)
        assert destination.read_bytes() == b"sentinel"


def test_destination_laws(store: Store, tmp_path: Path) -> None:
    _seed_random(store)
    backup = tmp_path / "world.bak"
    backup_database(store, backup)
    before = _snapshot(backup)
    victim = tmp_path / "victim.txt"  # overwrite replaces the entry, never a link target
    victim.write_text("keep me", encoding="utf-8")
    os.chmod(victim, 0o644)
    link = tmp_path / "link.db"
    link.symlink_to(victim)
    hard = tmp_path / "hard.db"
    os.link(victim, hard)
    for existing in (victim, link, hard):
        assert_refusals(
            EnvironmentError_,
            ("destination_exists", lambda existing=existing: restore_database(backup, existing)),
            ("backup_exists", lambda existing=existing: backup_database(store, existing)),
        )
    restore_database(backup, link, overwrite=True)
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert hard.read_text(encoding="utf-8") == "keep me"
    assert not link.is_symlink()
    if os.name != "nt":
        assert _mode(link) == 0o600
    assert _snapshot(link) == before
    backup_database(store, hard, overwrite=True)
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert _snapshot(hard) == before
    if os.name != "nt":
        assert _mode(hard) == 0o600
    for destination in (tmp_path, victim / "child.db"):
        assert_refusals(
            EnvironmentError_,
            (
                "bad_destination",
                lambda destination=destination: backup_database(store, destination, overwrite=True),
            ),
            (
                "bad_destination",
                lambda destination=destination: restore_database(
                    backup, destination, overwrite=True
                ),
            ),
        )
    spellings = [store.path]
    # Windows: the working directory and the database may sit on
    # different drives (C: against D:), where relpath raises
    # ValueError and no relative spelling exists. The absolute
    # spelling above still names the live file, and the guard must
    # refuse it typed, never crash.
    with contextlib.suppress(ValueError):
        spellings.append(Path(os.path.relpath(store.path)))
    spellings.append(tmp_path / ".." / tmp_path.name / store.path.name)
    for spelling in spellings:  # the live file, under every spelling
        with raises_code(EnvironmentError_, "bad_destination"):
            backup_database(store, spelling, overwrite=True)
    for suffix in ("-wal", "-shm", "-journal"):  # live sidecars are not destinations
        sidecar = Path(f"{store.path}{suffix}")
        sidecar_bytes = sidecar.read_bytes() if sidecar.exists() else None
        with raises_code(EnvironmentError_, "bad_destination"):
            backup_database(store, sidecar, overwrite=True)
        assert (sidecar.read_bytes() if sidecar.exists() else None) == sidecar_bytes
    with raises_code(EnvironmentError_, "bad_destination"):
        restore_database(backup, backup, overwrite=True)
    source_link = tmp_path / "source-link.bak"
    source_link.symlink_to(backup)
    with raises_code(EnvironmentError_, "bad_destination"):
        restore_database(backup, source_link, overwrite=True)
    via_link = tmp_path / "via-link.db"  # restoring *from* a link reads through it
    restore_database(source_link, via_link)
    assert source_link.is_symlink() and _snapshot(via_link) == before
    assert [name for name in tmp_path.iterdir() if name.suffix == ".tmp"] == []


def test_path_and_overwrite_shapes(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup = tmp_path / "world.bak"
    backup_database(store, backup)

    class TextPath(os.PathLike[str]):
        def __fspath__(self) -> str:
            return str(tmp_path / "custom.db")

    assert restore_database(str(backup), TextPath())["path"] == str(tmp_path / "custom.db")
    monkeypatch.chdir(tmp_path)
    assert restore_database("world.bak", "relative.db")["path"] == "relative.db"
    assert (tmp_path / "relative.db").is_file()
    unicode_backup = tmp_path / "sp ace ☃.bak"
    assert backup_database(store, unicode_backup)["path"] == str(unicode_backup)
    for bad in (None, 7, 1.5, b"bytes.db", ["x.db"], {"x": 1}):
        with raises_code(EnvironmentError_, "bad_destination"):
            backup_database(store, bad)  # type: ignore[arg-type]
        with raises_code(EnvironmentError_, "bad_backup"):
            restore_database(bad, tmp_path / "x.db")  # type: ignore[arg-type]
        with raises_code(EnvironmentError_, "bad_destination"):
            restore_database(backup, bad)  # type: ignore[arg-type]

    class IntPath(os.PathLike[str]):  # a caller breaking the __fspath__ contract
        def __fspath__(self) -> str:
            return 7  # type: ignore[return-value]

    for bad_path in ("a\0b.db", IntPath()):
        with raises_code(EnvironmentError_, "bad_destination"):
            backup_database(store, bad_path)  # type: ignore[arg-type]
        with raises_code(EnvironmentError_, "bad_backup"):
            restore_database(bad_path, tmp_path / "x.db")  # type: ignore[arg-type]
        with raises_code(EnvironmentError_, "bad_destination"):
            restore_database(backup, bad_path)  # type: ignore[arg-type]
    for bad_overwrite in (1, 0, "true", "false", None, [], 1.0):
        with raises_code(EnvironmentError_, "bad_destination"):
            backup_database(store, backup, overwrite=bad_overwrite)  # type: ignore[arg-type]
        with raises_code(EnvironmentError_, "bad_destination"):
            restore_database(backup, tmp_path / "x.db", overwrite=bad_overwrite)  # type: ignore[arg-type]
    assert not (tmp_path / "x.db").exists()


def test_failed_copies_and_memory_stores(tmp_path: Path) -> None:
    closed = Store.open(tmp_path / "closed.db")
    closed.close()
    destination = tmp_path / "copy.bak"
    destination.write_bytes(b"sentinel")
    with raises_code(EnvironmentError_, "copy_failed"):
        backup_database(closed, destination, overwrite=True)
    assert destination.read_bytes() == b"sentinel"
    fresh = tmp_path / "fresh.bak"
    with raises_code(EnvironmentError_, "copy_failed"):
        backup_database(closed, fresh)
    assert not fresh.exists()
    assert [name for name in tmp_path.iterdir() if name.suffix == ".tmp"] == []
    with Store.open(":memory:") as memory:
        with memory.transaction() as conn:
            conn.execute(
                "INSERT INTO depots(id, code, name, created_at) VALUES (1, 'N', 'North', ?)", (NOW,)
            )
        memory_backup = tmp_path / "memory.bak"
        backup_database(memory, memory_backup)
        expected = _snapshot(memory_backup)
    restored = tmp_path / "memory.db"
    restore_database(memory_backup, restored)
    assert _snapshot(restored) == expected


def test_backup_sees_committed_wal(store: Store, tmp_path: Path) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(id, code, name, created_at) VALUES (1, 'N', 'North', ?)", (NOW,)
        )
    # The row may live only in the WAL; backup must still capture it.
    backup = tmp_path / "wal.bak"
    backup_database(store, backup)
    connection = sqlite3.connect(f"{backup.resolve().as_uri()}?mode=ro", uri=True)
    try:
        assert connection.execute("SELECT code FROM depots").fetchall() == [("N",)]
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    finally:
        connection.close()
    assert not Path(f"{backup}-wal").exists()
    assert not Path(f"{backup}-shm").exists()
