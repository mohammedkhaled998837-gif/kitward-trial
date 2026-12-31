from __future__ import annotations

import io
import json
import logging
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from kitward.errors import EnvironmentError_, ValidationError
from kitward.observability import (
    clear_error_hooks,
    configure_logging,
    get_logger,
    health,
    health_check,
    log_event,
    metrics,
    metrics_prometheus,
)
from kitward.store import MIGRATIONS, Store

LATEST_SCHEMA = max(version for version, _ in MIGRATIONS)

NOW = "2026-01-01T00:00:00Z"


@pytest.fixture(autouse=True)
def clean_kitward_logger() -> Iterator[None]:
    yield
    clear_error_hooks()
    logger = logging.getLogger("kitward")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)
    logger.propagate = True


def seed(store: Store) -> None:
    """Fixed fleet and ledger; every expected number below derives from it."""
    conn = store.connection
    conn.executescript(
        """
        INSERT INTO depots (id, code, name, created_at) VALUES
            (1, 'north', 'North Depot', '2026-01-01T00:00:00Z'),
            (2, 'south', 'South Depot', '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, created_at) VALUES
            (1, 'acme', 'Acme Builders', '2026-01-01T00:00:00Z'),
            (2, 'globex', 'Globex', '2026-01-01T00:00:00Z');
        INSERT INTO categories (id, code, name, created_at) VALUES
            (1, 'power', 'Power tools', '2026-01-01T00:00:00Z');
        INSERT INTO assets (id, code, name, category_id, depot_id, daily_rate_cents,
                            deposit_cents, replacement_cents, meter_hours,
                            service_interval_hours, last_service_meter, status, created_at)
        VALUES
            (1, 'gen-1', 'Generator', 1, 1, 5000, 20000, 900000, 500, 250, 200,
             'available', '2026-01-01T00:00:00Z'),
            (2, 'saw-1', 'Saw', 1, 1, 1500, 5000, 120000, 100, 250, 0,
             'available', '2026-01-01T00:00:00Z'),
            (3, 'mix-1', 'Mixer', 1, 2, 3000, 10000, 400000, 1000, 100, 0,
             'maintenance', '2026-01-01T00:00:00Z'),
            (4, 'old-1', 'Retired drill', 1, 2, 1000, 2000, 50000, 9999, 10, 0,
             'retired', '2026-01-01T00:00:00Z');
        INSERT INTO kits (id, code, name, created_at)
        VALUES (1, 'site-kit', 'Site kit', '2026-01-01T00:00:00Z');
        INSERT INTO kit_items (kit_id, asset_id) VALUES (1, 1), (1, 2);
        INSERT INTO reservations (id, customer_id, starts_at, ends_at, status, created_at)
        VALUES
            (1, 1, '2025-12-20T09:00:00Z', '2025-12-22T09:00:00Z',
             'confirmed', '2026-01-01T00:00:00Z'),
            (2, 1, '2025-12-01T09:00:00Z', '2025-12-03T09:00:00Z',
             'fulfilled', '2026-01-01T00:00:00Z'),
            (3, 2, '2999-01-01T09:00:00Z', '2999-01-03T09:00:00Z',
             'confirmed', '2026-01-01T00:00:00Z'),
            (4, 2, '2999-02-01T09:00:00Z', '2999-02-02T09:00:00Z',
             'draft', '2026-01-01T00:00:00Z'),
            (5, 2, '2025-11-01T09:00:00Z', '2025-11-02T09:00:00Z',
             'cancelled', '2026-01-01T00:00:00Z');
        INSERT INTO rentals (id, reservation_id, checked_out_at, due_at, returned_at,
                             status, deposit_held_cents, created_at)
        VALUES
            (1, 1, '2025-12-20T09:00:00Z', '2020-12-22T09:00:00Z', NULL,
             'out', 5000, '2026-01-01T00:00:00Z'),
            (2, 2, '2025-12-01T09:00:00Z', '2025-12-03T09:00:00Z',
             '2025-12-03T08:00:00Z', 'returned', 4000, '2026-01-01T00:00:00Z'),
            (3, 3, '2999-01-01T09:00:00Z', '2999-01-03T09:00:00Z', NULL,
             'out', 0, '2026-01-01T00:00:00Z');
        INSERT INTO charges (rental_id, kind, amount_cents, created_at) VALUES
            (1, 'rental', 10000, '2026-01-01T00:00:00Z'),
            (1, 'late', 1500, '2026-01-01T00:00:00Z'),
            (2, 'rental', 8000, '2026-01-01T00:00:00Z'),
            (2, 'other', -500, '2026-01-01T00:00:00Z');
        INSERT INTO payments (customer_id, rental_id, kind, amount_cents, note, created_at)
        VALUES
            (1, 1, 'payment', 12000, '', '2026-01-01T00:00:00Z'),
            (1, 1, 'writeoff', 1000, '', '2026-01-01T00:00:00Z'),
            (1, 1, 'refund', 500, 'goodwill', '2026-01-01T00:00:00Z'),
            (1, 1, 'deposit', 3000, '', '2026-01-01T00:00:00Z'),
            (1, 2, 'refund', 2000, 'deposit refund for rental 2', '2026-01-01T00:00:00Z');
        INSERT INTO maintenance_orders (asset_id, kind, starts_at, ends_at, status, created_at)
        VALUES
            (3, 'service', '2026-01-02T09:00:00Z', '2026-01-02T17:00:00Z',
             'in_progress', '2026-01-01T00:00:00Z'),
            (1, 'inspection', '2026-01-05T09:00:00Z', '2026-01-05T10:00:00Z',
             'scheduled', '2026-01-01T00:00:00Z'),
            (2, 'repair', '2025-12-01T09:00:00Z', '2025-12-01T12:00:00Z',
             'done', '2026-01-01T00:00:00Z');
        INSERT INTO inspections (asset_id, rental_id, result, created_at)
        VALUES (2, 2, 'pass', '2026-01-01T00:00:00Z');
        INSERT INTO transfers (asset_id, from_depot_id, to_depot_id, starts_at, ends_at,
                               status, created_at)
        VALUES
            (2, 1, 2, '2026-01-03T09:00:00Z', '2026-01-03T12:00:00Z',
             'planned', '2026-01-01T00:00:00Z'),
            (3, 2, 1, '2025-12-10T09:00:00Z', '2025-12-10T12:00:00Z',
             'received', '2026-01-01T00:00:00Z');
        INSERT INTO audit_log (actor, action, entity, entity_id, created_at) VALUES
            ('tester', 'create', 'asset', 1, '2026-01-01T00:00:00Z'),
            ('tester', 'create', 'asset', 2, '2026-01-01T00:00:00Z');
        """
    )


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def test_json_log_line_parses_and_carries_event_fields() -> None:
    stream = io.StringIO()
    configure_logging("debug", "json", stream=stream)
    log_event(get_logger("rentals"), "rental_checked_out", rental_id=7, deposit_cents=5000)

    payload = json.loads(stream.getvalue())
    assert payload["level"] == "INFO"
    assert payload["logger"] == "kitward.rentals"
    assert payload["message"] == "rental_checked_out"
    assert payload["event"] == "rental_checked_out"
    assert payload["rental_id"] == 7
    assert payload["deposit_cents"] == 5000
    assert payload["timestamp"].endswith("Z")


def test_json_base_fields_win_over_event_fields() -> None:
    stream = io.StringIO()
    configure_logging("info", "json", stream=stream)
    log_event(get_logger("kitward.cli"), "command_finished", level="spoofed", exit_status=0)

    payload = json.loads(stream.getvalue())
    assert payload["level"] == "INFO"
    assert payload["logger"] == "kitward.cli"
    assert payload["exit_status"] == 0


def test_text_log_line_includes_fields_as_pairs() -> None:
    stream = io.StringIO()
    configure_logging("info", "text", stream=stream)
    log_event(get_logger("bookings"), "reservation_confirmed", reservation_id=3)

    line = stream.getvalue().strip()
    assert "INFO kitward.bookings reservation_confirmed" in line
    assert "reservation_id=3" in line


def test_level_filters_below_threshold() -> None:
    stream = io.StringIO()
    configure_logging("warning", "json", stream=stream)
    log_event(get_logger("rentals"), "quiet_event")
    get_logger("rentals").warning("loud_event")

    lines = stream.getvalue().strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["message"] == "loud_event"


def test_environment_supplies_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KITWARD_LOG_LEVEL", "error")
    monkeypatch.setenv("KITWARD_LOG_FORMAT", "json")
    stream = io.StringIO()
    logger = configure_logging(stream=stream)

    assert logger.level == logging.ERROR
    log_event(get_logger("cli"), "suppressed")
    assert stream.getvalue() == ""


def test_explicit_arguments_override_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KITWARD_LOG_LEVEL", "error")
    monkeypatch.setenv("KITWARD_LOG_FORMAT", "json")
    stream = io.StringIO()
    configure_logging("info", "text", stream=stream)
    log_event(get_logger("cli"), "visible")

    assert "INFO kitward.cli visible" in stream.getvalue()


@pytest.mark.parametrize(("level", "fmt"), [("chatty", None), (None, "xml"), ("", "yaml")])
def test_invalid_level_or_format_is_a_validation_error(level: str | None, fmt: str | None) -> None:
    with pytest.raises(ValidationError):
        configure_logging(level, fmt, stream=io.StringIO())


def test_invalid_environment_value_is_a_validation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KITWARD_LOG_LEVEL", "verbose")
    with pytest.raises(ValidationError):
        configure_logging(stream=io.StringIO())


def test_reconfiguring_replaces_handler_without_duplicates() -> None:
    first, second = io.StringIO(), io.StringIO()
    configure_logging("info", "json", stream=first)
    logger = configure_logging("info", "json", stream=second)
    configure_logging("info", "json", stream=second)

    ours = [h for h in logger.handlers if getattr(h, "kitward_handler", False)]
    assert len(ours) == 1
    log_event(get_logger("cli"), "only_once")
    assert first.getvalue() == ""
    assert len(second.getvalue().strip().splitlines()) == 1


def test_reconfiguring_keeps_foreign_handlers() -> None:
    logger = logging.getLogger("kitward")
    foreign = logging.NullHandler()
    logger.addHandler(foreign)
    configure_logging("info", "text", stream=io.StringIO())
    configure_logging("debug", "json", stream=io.StringIO())
    assert foreign in logger.handlers


def test_get_logger_prefixes_bare_names_and_rejects_blank() -> None:
    assert get_logger("upkeep").name == "kitward.upkeep"
    assert get_logger("kitward.upkeep").name == "kitward.upkeep"
    assert get_logger("kitward").name == "kitward"
    with pytest.raises(ValidationError):
        get_logger("  ")


def test_log_event_rejects_blank_event() -> None:
    configure_logging("info", "json", stream=io.StringIO())
    with pytest.raises(ValidationError):
        log_event(get_logger("cli"), " ")


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


def test_health_reports_exact_counts_on_seeded_store(store: Store) -> None:
    seed(store)
    report = health(store)

    assert report["status"] == "ok"
    assert report["reasons"] == []
    assert report["integrity"] == "ok"
    assert report["foreign_key_violations"] == 0
    assert report["schema_version"] == LATEST_SCHEMA
    assert report["database_path"] == str(store.path)
    assert report["database_size_bytes"] == store.path.stat().st_size > 0
    assert report["counts"] == {
        "depots": 2,
        "customers": 2,
        "categories": 1,
        "assets": 4,
        "kits": 1,
        "reservations": 5,
        "rentals": 3,
        "maintenance_orders": 3,
        "inspections": 1,
        "transfers": 2,
        "charges": 4,
        "payments": 5,
        "audit_log": 2,
    }
    # Rental 1 is out past a 2020 due date; rental 3 is out until 2999.
    assert report["overdue_rentals"] == 1
    # gen-1 ran 300h on a 250h interval, mix-1 ran 1000h on 100h; the
    # retired drill is far past its interval but retired assets are excluded.
    assert report["maintenance_due"] == 2


def test_health_on_empty_memory_store() -> None:
    with Store.open(":memory:") as memory:
        report = health(memory)
    assert report["status"] == "ok"
    assert report["database_path"] == ":memory:"
    assert report["database_size_bytes"] == 0
    assert report["schema_version"] == LATEST_SCHEMA
    assert set(report["counts"].values()) == {0}
    assert report["overdue_rentals"] == 0
    assert report["maintenance_due"] == 0


def test_health_degrades_on_foreign_key_violation(store: Store) -> None:
    seed(store)
    store.connection.execute("PRAGMA foreign_keys = OFF")
    store.connection.execute(
        "INSERT INTO charges (rental_id, kind, amount_cents, created_at) "
        "VALUES (999, 'other', 100, ?)",
        (NOW,),
    )
    store.connection.execute("PRAGMA foreign_keys = ON")

    report = health(store)
    assert report["status"] == "degraded"
    assert report["foreign_key_violations"] == 1
    assert report["reasons"] == ["1 foreign key violation(s)"]


def test_health_degrades_when_database_file_is_missing(tmp_path: Path) -> None:
    path = tmp_path / "kitward.db"
    store = Store.open(path)
    # Close first: Windows cannot unlink a file that is still open.
    store.close()
    path.unlink()
    report = health(store)
    assert report["status"] == "degraded"
    assert report["database_size_bytes"] == 0
    # Exact list (review-0926 V2): closing first for Windows makes
    # every guarded query fail by name, then the missing file itself.
    closed = "could not be read: Cannot operate on a closed database."
    assert report["reasons"] == [
        f"integrity check {closed}",
        f"foreign key check {closed}",
        f"schema migrations {closed}",
        f"foreign key enforcement {closed}",
        f"journal mode {closed}",
        f"entity counts {closed}",
        f"overdue rentals {closed}",
        f"maintenance due {closed}",
        "integrity check reported: unreadable",
        f"schema version 0 is not the latest {LATEST_SCHEMA}",
        f"database file is missing: {path}",
    ]


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def test_metrics_reports_exact_status_counts_and_money(store: Store) -> None:
    seed(store)
    assert metrics(store) == {
        "assets_by_status": {"available": 2, "maintenance": 1, "retired": 1, "lost": 0},
        "reservations_by_status": {
            "draft": 1,
            "confirmed": 2,
            "cancelled": 1,
            "fulfilled": 1,
            "expired": 0,
        },
        "rentals_by_status": {"out": 2, "returned": 1},
        "maintenance_by_status": {"scheduled": 1, "in_progress": 1, "done": 1, "cancelled": 0},
        "transfers_by_status": {"planned": 1, "in_transit": 0, "received": 1, "cancelled": 0},
        # 10000 + 1500 + 8000 - 500.
        "charges_cents": 19000,
        # Settlements: 12000 payment + 1000 writeoff - 500 goodwill refund.
        # The 3000 deposit receipt and the 2000 deposit refund are both
        # custody money and excluded.
        "payments_cents": 12500,
        "balance_cents": 6500,
        # 5000 + 4000 held at checkout, minus the 2000 deposit refund.
        "deposits_held_cents": 7000,
    }


def test_metrics_on_empty_store_are_zero() -> None:
    with Store.open(":memory:") as memory:
        report = metrics(memory)
    assert report["charges_cents"] == 0
    assert report["payments_cents"] == 0
    assert report["balance_cents"] == 0
    assert report["deposits_held_cents"] == 0
    for key in (
        "assets_by_status",
        "reservations_by_status",
        "rentals_by_status",
        "maintenance_by_status",
        "transfers_by_status",
    ):
        assert set(report[key].values()) == {0}


# ---------------------------------------------------------------------------
# Health checks and Prometheus exposition
# ---------------------------------------------------------------------------


def test_health_checks_list_covers_hard_and_operational_checks(store: Store) -> None:
    seed(store)
    checks = {check["name"]: check for check in health(store)["checks"]}

    assert checks["integrity"] == {"name": "integrity", "status": "ok", "detail": "ok"}
    assert checks["foreign_keys"]["status"] == "ok"
    assert checks["schema_version"]["status"] == "ok"
    assert checks["schema_version"]["detail"] == f"version {LATEST_SCHEMA} of {LATEST_SCHEMA}"
    assert checks["database_file"]["status"] == "ok"
    assert checks["database_writable"]["status"] == "ok"
    # Operational warnings are visible but never degrade the status alone.
    assert checks["overdue_rentals"]["status"] == "warning"
    assert checks["maintenance_due"]["status"] == "warning"


def test_metrics_prometheus_exposition_is_exact(store: Store) -> None:
    seed(store)
    text = metrics_prometheus(store)

    assert text.endswith("\n")
    assert "# HELP kitward_up 1 when the database health status is ok" in text
    assert "# TYPE kitward_up gauge\nkitward_up 1\n" in text
    assert f"kitward_schema_version {LATEST_SCHEMA}\n" in text
    assert 'kitward_assets{status="available"} 2\n' in text
    assert 'kitward_assets{status="lost"} 0\n' in text
    assert 'kitward_reservations{status="confirmed"} 2\n' in text
    assert "kitward_charges_cents 19000\n" in text
    assert "kitward_payments_cents 12500\n" in text
    assert "kitward_balance_cents 6500\n" in text
    assert "kitward_deposits_held_cents 7000\n" in text
    # Every sample line belongs to a declared family.
    declared = {line.split()[2] for line in text.splitlines() if line.startswith("# TYPE ")}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            assert line.split("{")[0].split()[0] in declared


def test_health_check_is_the_primary_health_entry_point(store: Store) -> None:
    seed(store)
    assert health_check(store)["status"] == "ok"
    assert health(store)["checks"] == health_check(store)["checks"]


def test_text_log_event_cannot_forge_a_second_line() -> None:
    stream = io.StringIO()
    configure_logging("info", "text", stream=stream)
    log_event(get_logger("cli"), "real_event\n2026-01-01T00:00:00Z INFO kitward.cli forged")
    get_logger("cli").warning("plain\nforged")

    lines = stream.getvalue().splitlines()
    assert len(lines) == 2
    assert "real_event\\n2026-01-01" in lines[0]
    assert "plain\\nforged" in lines[1]


def test_health_degrades_on_migration_gap(store: Store) -> None:
    # MAX(version) is still the latest, but a missing middle migration
    # means the schema was never fully applied: not ok.
    store.connection.execute("DELETE FROM schema_migrations WHERE version = 2")
    report = health(store)
    assert report["status"] == "degraded"
    assert any("migration" in reason for reason in report["reasons"])


def test_health_degrades_instead_of_crashing_on_missing_table(store: Store) -> None:
    store.connection.execute("DROP TABLE charges")
    report = health(store)
    assert report["status"] == "degraded"
    assert report["reasons"]


def test_metrics_prometheus_escapes_carriage_return_in_labels(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kitward.health_metrics as health_metrics

    report = metrics(store)
    report["assets_by_status"] = {'a\rb"c\\d\ne': 3}
    monkeypatch.setattr(health_metrics, "metrics", lambda _store: report)
    text = metrics_prometheus(store)
    assert 'kitward_assets{status="a\\rb\\"c\\\\d\\ne"} 3\n' in text
    for line in text.splitlines():
        assert "\r" not in line


def test_metrics_prometheus_still_reports_up_zero_on_missing_table(store: Store) -> None:
    store.connection.execute("DROP TABLE charges")
    text = metrics_prometheus(store)
    assert "kitward_up 0\n" in text


def test_health_check_result_is_the_monitoring_contract(store: Store) -> None:
    # Schedulers and container healthchecks read status/reasons/checks;
    # pin the exact shape so a refactor cannot silently break them.
    report = health_check(store)
    assert set(report) == {
        "status",
        "reasons",
        "checks",
        "integrity",
        "foreign_key_violations",
        "schema_version",
        "database_path",
        "database_size_bytes",
        "counts",
        "overdue_rentals",
        "maintenance_due",
    }
    assert report["status"] == "ok"
    assert report["reasons"] == []
    expected_checks = [
        "integrity",
        "foreign_keys",
        "schema_version",
        "database_file",
        "database_writable",
        "overdue_rentals",
        "maintenance_due",
    ]
    if not hasattr(os, "geteuid"):
        # Windows reports no effective user and its mode bits always
        # read 0666, so the permission check cannot run there; the
        # contract names that plainly as one extra check instead of
        # silently omitting it.
        expected_checks.append("file_permissions")
        permissions = report["checks"][-1]
        assert permissions["status"] == "ok"
        assert permissions["detail"] == "file permissions not checked on this platform"
    assert [check["name"] for check in report["checks"]] == expected_checks
    assert all(set(check) == {"name", "status", "detail"} for check in report["checks"])
    assert "kitward_up 1\n" in metrics_prometheus(store)


def test_configure_logging_rejects_non_text_level_and_format() -> None:
    with pytest.raises(ValidationError):
        configure_logging(10**5000, stream=io.StringIO())  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        configure_logging(fmt=123, stream=io.StringIO())  # type: ignore[arg-type]


def test_log_event_logger_field_does_not_crash_and_base_wins() -> None:
    stream = io.StringIO()
    configure_logging("info", "json", stream=stream)
    log_event(get_logger("cli"), "ev", logger="fake", timestamp="1970", message="fake")
    payload = json.loads(stream.getvalue())
    assert payload["logger"] == "kitward.cli"
    assert payload["message"] == "ev"
    assert payload["timestamp"] != "1970"


def test_text_log_field_key_cannot_forge_a_second_line() -> None:
    stream = io.StringIO()
    configure_logging("info", "text", stream=stream)
    log_event(get_logger("cli"), "ev", **{"a\nforged line": 1})
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    assert "a\\nforged line=1" in lines[0]


def test_log_event_unrenderable_values_still_produce_one_line() -> None:
    stream = io.StringIO()
    configure_logging("info", "json", stream=stream)
    circular: dict[str, object] = {}
    circular["self"] = circular

    class Bad:
        def __str__(self) -> str:
            raise RuntimeError("no str")

    log_event(
        get_logger("cli"),
        "ev",
        huge=10**5000,
        circular=circular,
        bad=Bad(),
        ratio=float("inf"),
        missing=float("nan"),
    )
    # Strict JSON: no Infinity/NaN literals, and the line is not lost.
    payload = json.loads(
        stream.getvalue(), parse_constant=lambda name: (_ for _ in ()).throw(ValueError(name))
    )
    assert payload["event"] == "ev"
    assert isinstance(payload["huge"], str)
    assert isinstance(payload["ratio"], str)

    text_stream = io.StringIO()
    configure_logging("info", "text", stream=text_stream)
    log_event(get_logger("cli"), "ev", huge=10**5000, bad=Bad())
    assert len(text_stream.getvalue().splitlines()) == 1


def test_health_degrades_when_database_path_is_a_directory(tmp_path: Path) -> None:
    path = tmp_path / "kitward.db"
    store = Store.open(path)
    # Close first: Windows cannot unlink a file that is still open.
    store.close()
    path.unlink()
    path.mkdir()
    report = health(store)
    assert report["status"] == "degraded"
    checks = {check["name"]: check for check in report["checks"]}
    assert checks["database_file"]["status"] == "degraded"
    assert report["reasons"]


def test_metrics_refuse_non_integer_money_instead_of_truncating(store: Store) -> None:
    seed(store)
    store.connection.execute(
        "UPDATE charges SET amount_cents = 100.9 WHERE rental_id = 1 AND kind = 'rental'"
    )
    with pytest.raises(EnvironmentError_):
        metrics(store)
    # A scrape still answers, and reports down rather than zeroed money as ok.
    assert "kitward_up 0\n" in metrics_prometheus(store)


def test_compose_delivers_sentry_dsn_as_optional_secret_file() -> None:
    root = Path(__file__).resolve().parent.parent
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    # The DSN arrives as a mounted secret file owned by the image user
    # with owner-only permissions, matching what the reader enforces.
    assert "source: kitward_sentry_dsn" in compose
    assert "target: kitward_sentry_dsn" in compose
    assert 'uid: "10001"' in compose
    assert 'gid: "10001"' in compose
    assert "mode: 0600" in compose
    # Optional: the stack runs with error tracking off by default, and
    # the pointer defaults to blank (unset) rather than a missing file.
    assert "required: false" in compose
    assert "KITWARD_SENTRY_DSN_FILE: ${KITWARD_SENTRY_DSN_FILE:-}" in compose
    assert "KITWARD_SENTRY_DSN_SECRET_FILE" in compose
    # The DSN itself is never an environment value or build argument.
    assert "KITWARD_SENTRY_DSN:" not in compose
    assert "KITWARD_SENTRY_DSN=" not in compose
    security = (root / "docs" / "security.md").read_text(encoding="utf-8")
    assert "/run/secrets/kitward_sentry_dsn" in security
    assert "KITWARD_SENTRY_DSN_SECRET_FILE" in security
    # The secret-manager delivery contract and rotation steps are
    # documented for each supported manager, not just Compose.
    for manager in ("HashiCorp Vault", "AWS Secrets Manager", "GCP Secret Manager"):
        assert manager in security
    assert "defaultMode: 0o600" in security
    assert "### Rotating the DSN" in security
    # The example env documents the Compose secret wiring but carries
    # no DSN value of its own.
    example = (root / ".env.example").read_text(encoding="utf-8")
    assert "#KITWARD_SENTRY_DSN_FILE=/run/secrets/kitward_sentry_dsn" in example
    assert "#KITWARD_SENTRY_DSN_SECRET_FILE=" in example
    assert "\nKITWARD_SENTRY_DSN=" not in example
