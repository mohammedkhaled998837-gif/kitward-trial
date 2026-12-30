"""Health-check and Prometheus wiring: degradation, never a crash.

The monitoring contract is that ``health_check`` answers ``degraded``
about a broken database and ``metrics_prometheus`` still answers
``kitward_up 0``; these tests pin the hostile shapes behind that
promise plus the operational gauges a scrape job alerts on.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import kitward.health_metrics as health_metrics
from kitward.health_metrics import health_check, metrics_prometheus
from kitward.store import MIGRATIONS, Store

LATEST_SCHEMA = max(version for version, _ in MIGRATIONS)


def _checks(report: dict[str, object]) -> dict[str, dict[str, str]]:
    checks = report["checks"]
    assert isinstance(checks, list)
    return {check["name"]: check for check in checks}


def _hand_made_migrations(store: Store, version: object) -> None:
    # The shipped table's INTEGER PRIMARY KEY rejects non-integer
    # versions, so a malformed version means the table itself was
    # hand-made; health must degrade about it, never crash on int().
    store.connection.execute("DROP TABLE schema_migrations")
    store.connection.execute("CREATE TABLE schema_migrations (version, applied_at)")
    store.connection.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, 'x')", (version,)
    )


def test_health_degrades_on_non_integer_migration_version(store: Store) -> None:
    _hand_made_migrations(store, "abc")
    report = health_check(store)
    assert report["status"] == "degraded"
    assert _checks(report)["schema_version"]["status"] == "degraded"
    assert any("schema migrations" in reason for reason in report["reasons"])
    assert "abc" not in " ".join(report["reasons"])


def test_health_degrades_on_float_migration_version(store: Store) -> None:
    _hand_made_migrations(store, 1.5)
    report = health_check(store)
    assert report["status"] == "degraded"
    assert _checks(report)["schema_version"]["status"] == "degraded"


def test_health_degrades_when_foreign_key_enforcement_is_off(store: Store) -> None:
    # No violations exist, but this connection would not refuse one:
    # that is not a healthy database handle.
    store.connection.execute("PRAGMA foreign_keys = OFF")
    report = health_check(store)
    assert report["status"] == "degraded"
    assert report["foreign_key_violations"] == 0
    assert _checks(report)["foreign_keys"] == {
        "name": "foreign_keys",
        "status": "degraded",
        "detail": "enforcement off on this connection; 0 violation(s)",
    }
    assert report["reasons"] == ["foreign key enforcement is off on this connection"]


def test_health_degrades_when_journal_mode_is_not_wal(store: Store) -> None:
    store.connection.execute("PRAGMA journal_mode = DELETE")
    report = health_check(store)
    assert report["status"] == "degraded"
    assert _checks(report)["database_file"]["status"] == "degraded"
    assert "journal mode is delete, not wal" in report["reasons"]


@pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666")
def test_health_degrades_when_database_file_is_group_or_world_accessible(store: Store) -> None:
    # The database file is the security boundary; loosening it after
    # open must show up in health, not stay silently ok.
    store.path.chmod(0o644)
    report = health_check(store)
    assert report["status"] == "degraded"
    assert _checks(report)["database_file"]["status"] == "degraded"
    assert f"database file is group/world accessible (mode 0644): {store.path}" in report["reasons"]


@pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666")
def test_health_degrades_when_wal_sidecar_is_group_or_world_accessible(store: Store) -> None:
    store.connection.execute(
        "INSERT INTO depots (code, name, active, created_at) "
        "VALUES ('NORTH', 'North', 1, '2026-01-01T00:00:00Z')"
    )
    wal = Path(f"{store.path}-wal")
    assert wal.exists()
    wal.chmod(0o640)
    report = health_check(store)
    assert report["status"] == "degraded"
    assert f"database sidecar is group/world accessible (mode 0640): {wal}" in report["reasons"]


def test_health_ok_on_owner_only_wal_database(store: Store) -> None:
    report = health_check(store)
    assert report["status"] == "ok"
    assert report["reasons"] == []
    assert _checks(report)["foreign_keys"]["detail"] == "0 violation(s)"
    assert _checks(report)["database_file"]["detail"].endswith(f"bytes at {store.path}")


def test_prometheus_exposes_operational_gauges(store: Store) -> None:
    store.connection.execute(
        "INSERT INTO depots (code, name, active, created_at) "
        "VALUES ('NORTH', 'North', 1, '2026-01-01T00:00:00Z')"
    )
    text = metrics_prometheus(store)
    assert "kitward_up 1\n" in text
    assert f"kitward_schema_version {LATEST_SCHEMA}\n" in text
    assert "kitward_foreign_key_violations 0\n" in text
    assert "kitward_overdue_rentals 0\n" in text
    assert "kitward_maintenance_due 0\n" in text
    assert 'kitward_entity_records{entity="depots"} 1\n' in text
    assert 'kitward_entity_records{entity="assets"} 0\n' in text
    # 0 ok, 1 warning, 2 degraded: one sample per named check.
    assert 'kitward_health_check_status{check="integrity"} 0\n' in text
    assert 'kitward_health_check_status{check="database_writable"} 0\n' in text
    assert 'kitward_health_check_status{check="overdue_rentals"} 0\n' in text
    wal = Path(f"{store.path}-wal")
    wal_bytes = wal.stat().st_size if wal.exists() else 0
    assert f"kitward_database_wal_size_bytes {wal_bytes}\n" in text
    declared = {line.split()[2] for line in text.splitlines() if line.startswith("# TYPE ")}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            assert line.split("{")[0].split()[0] in declared


def test_prometheus_health_check_status_encodes_warning_and_degraded(store: Store) -> None:
    store.connection.execute("PRAGMA foreign_keys = OFF")
    text = metrics_prometheus(store)
    assert "kitward_up 0\n" in text
    assert 'kitward_health_check_status{check="foreign_keys"} 2\n' in text
    assert 'kitward_health_check_status{check="integrity"} 0\n' in text


def test_prometheus_still_answers_up_zero_when_health_check_raises(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_store: Store) -> dict[str, object]:
        raise RuntimeError("health exploded")

    monkeypatch.setattr(health_metrics, "health_check", broken)
    text = metrics_prometheus(store)
    assert "kitward_up 0\n" in text
    assert "kitward_schema_version 0\n" in text
    assert "kitward_database_size_bytes 0\n" in text
    assert 'kitward_health_check_status{check="integrity"} 2\n' in text
    assert "kitward_charges_cents 0\n" in text


def test_prometheus_still_answers_up_zero_on_malformed_migrations(store: Store) -> None:
    _hand_made_migrations(store, "abc")
    text = metrics_prometheus(store)
    assert "kitward_up 0\n" in text
    assert 'kitward_health_check_status{check="schema_version"} 2\n' in text


@pytest.mark.skipif(os.name != "posix", reason="permission bits are POSIX")
def test_health_memory_store_has_no_file_checks_to_fail() -> None:
    with Store.open(":memory:") as memory:
        report = health_check(memory)
    assert report["status"] == "ok"
    assert _checks(report)["database_file"] == {
        "name": "database_file",
        "status": "ok",
        "detail": "in-memory database",
    }


def test_prometheus_unreadable_wal_is_not_zero(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review-0926 V5: a WAL that cannot be inspected must not read as
    # 0 bytes; the gauge is absent and kitward_up drops so it alerts.
    real_stat = Path.stat

    def guarded_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if str(self).endswith("-wal"):
            raise PermissionError("wal unreadable")
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", guarded_stat)
    text = metrics_prometheus(store)
    assert "kitward_database_wal_size_bytes" not in text
    assert "kitward_up 0\n" in text
    report = health_check(store)
    assert report["status"] == "degraded"
    assert any("could not be inspected" in reason for reason in report["reasons"])
