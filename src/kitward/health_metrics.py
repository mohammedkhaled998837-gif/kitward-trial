"""Health checks and metrics for Kitward.

This module is the health-check surface: :func:`health_check` backs the
``kitward health`` command (exit 0 when ``ok``, exit 1 when
``degraded``) and :func:`metrics_prometheus` backs
``kitward metrics --prometheus``. There is no HTTP endpoint; schedulers
and container healthchecks run the command and read the exit code or
the ``kitward_up`` gauge. Read-only set-based SQL; money follows the
customer-statement definitions. A health check answers ``degraded``
about a broken database, never crashes on it, and the Prometheus
exposition still answers ``kitward_up 0`` so alerts can fire. The
checks themselves live in :mod:`kitward.health_metrics_checks`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from kitward.errors import EnvironmentError_, KitwardError
from kitward.health_metrics_checks import CHECK_NAMES as _CHECK_NAMES
from kitward.health_metrics_checks import COUNT_TABLES as _COUNT_TABLES
from kitward.health_metrics_checks import health_check as health_check
from kitward.ledger_rows import owed_extra_by_customer, owed_outstanding
from kitward.store import Store

__all__ = ["health", "health_check", "metrics", "metrics_prometheus"]

# Status vocabularies mirror the schema CHECK constraints, so a status
# with no rows still appears in metrics with a zero count.
_STATUS_TABLES = (
    ("assets_by_status", "assets", ("available", "maintenance", "retired", "lost")),
    (
        "reservations_by_status",
        "reservations",
        ("draft", "confirmed", "cancelled", "fulfilled", "expired"),
    ),
    ("rentals_by_status", "rentals", ("out", "returned")),
    (
        "maintenance_by_status",
        "maintenance_orders",
        ("scheduled", "in_progress", "done", "cancelled"),
    ),
    ("transfers_by_status", "transfers", ("planned", "in_transit", "received", "cancelled")),
)


def health(store: Store) -> dict[str, Any]:
    """Compatibility alias for :func:`health_check`."""
    return health_check(store)


def _counts_by_status(store: Store, table: str, statuses: tuple[str, ...]) -> dict[str, int]:
    counts = dict.fromkeys(statuses, 0)
    # Table names come only from the _STATUS_TABLES constant above.
    query = f"SELECT status, COUNT(*) AS total FROM {table} GROUP BY status"  # noqa: S608
    for row in store.fetch_all(query):
        counts[str(row["status"])] = int(row["total"])
    return counts


def metrics(store: Store) -> dict[str, Any]:
    """Fleet and money totals via grouped SQL; payments exclude deposits."""
    money = store.fetch_one(
        "SELECT "
        "(SELECT COALESCE(SUM(amount_cents), 0) FROM charges) AS charges_cents, "
        "(SELECT COALESCE(SUM(CASE "
        "WHEN kind = 'refund' AND lower(note) LIKE 'deposit refund%' THEN 0 "
        "WHEN kind = 'refund' THEN -amount_cents "
        "ELSE amount_cents END), 0) FROM payments "
        "WHERE kind IN ('payment', 'writeoff', 'refund')) AS payments_cents, "
        "(SELECT COALESCE(SUM(deposit_held_cents), 0) FROM rentals) "
        "- (SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
        "WHERE kind = 'refund' AND lower(note) LIKE 'deposit refund%') "
        "AS deposits_held_cents"
    )
    assert money is not None  # aggregate query always returns one row

    def exact_cents(label: str) -> int:
        # Money is integer cents; a REAL amount smuggled past the schema
        # must be refused, never silently truncated by int().
        value = money[label]
        if isinstance(value, bool) or not isinstance(value, int):
            raise EnvironmentError_(f"metrics {label} is not integer cents", code="bad_metrics")
        return value

    charges_cents = exact_cents("charges_cents")
    payments_cents = exact_cents("payments_cents")
    report: dict[str, Any] = {
        key: _counts_by_status(store, table, statuses) for key, table, statuses in _STATUS_TABLES
    }
    report.update(
        charges_cents=charges_cents,
        payments_cents=payments_cents,
        balance_cents=owed_outstanding(
            charges_cents, sum(owed_extra_by_customer(store).values()), payments_cents
        ),
        deposits_held_cents=exact_cents("deposits_held_cents"),
    )
    return report


def _escape(text: str, *, quote: bool = False) -> str:
    escaped = text.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n")
    return escaped.replace('"', '\\"') if quote else escaped


def _degraded_snapshot() -> dict[str, Any]:
    """Fallback health snapshot when the check itself cannot answer."""
    return {
        "status": "degraded",
        "reasons": ["health check could not be completed"],
        "checks": [
            {"name": name, "status": "degraded", "detail": "health check failed"}
            for name in _CHECK_NAMES
        ],
        "integrity": "unreadable",
        "foreign_key_violations": 0,
        "schema_version": 0,
        "database_path": "",
        "database_size_bytes": 0,
        "counts": dict.fromkeys(_COUNT_TABLES, 0),
        "overdue_rentals": 0,
        "maintenance_due": 0,
    }


def _wal_size_bytes(store: Store) -> int | None:
    """WAL size, 0 when no WAL file exists, None when it cannot be
    inspected: an unreadable WAL must not read as an empty one
    (review-0926 V5)."""
    if str(store.path) == ":memory:":
        return 0
    try:
        return Path(f"{store.path}-wal").stat().st_size
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def metrics_prometheus(store: Store) -> str:
    """Metrics as Prometheus text exposition: HELP/TYPE gauges, exact cents,
    and ``kitward_up`` mirroring health so alerts can fire on degradation."""
    try:
        snapshot = health_check(store)
    except Exception:
        # health_check degrades instead of crashing by contract; if
        # anything still escapes it, the scrape answers down rather
        # than failing, so the alert fires either way.
        snapshot = _degraded_snapshot()
    metrics_failed = False
    try:
        report = metrics(store)
    except (sqlite3.Error, KitwardError):
        # A scrape of a broken database must still answer with
        # kitward_up 0 so alerts fire, not fail the scrape outright.
        metrics_failed = True
        report = {key: dict.fromkeys(statuses, 0) for key, _table, statuses in _STATUS_TABLES}
        report.update(charges_cents=0, payments_cents=0, balance_cents=0, deposits_held_cents=0)
    lines: list[str] = []

    def gauge(name: str, help_text: str, samples: list[tuple[dict[str, str], int]]) -> None:
        lines.append(f"# HELP {name} {_escape(help_text)}")
        lines.append(f"# TYPE {name} gauge")
        for labels, value in samples:
            rendered = ",".join(
                f'{label}="{_escape(text, quote=True)}"' for label, text in sorted(labels.items())
            )
            lines.append(f"{name}{{{rendered}}} {value}" if labels else f"{name} {value}")

    wal_size_bytes = _wal_size_bytes(store)
    up = (
        1 if snapshot["status"] == "ok" and not metrics_failed and wal_size_bytes is not None else 0
    )
    gauge("kitward_up", "1 when the database health status is ok, 0 when degraded.", [({}, up)])
    gauge("kitward_schema_version", "Schema migration version.", [({}, snapshot["schema_version"])])
    gauge(
        "kitward_database_size_bytes",
        "Database size in bytes.",
        [({}, snapshot["database_size_bytes"])],
    )
    if wal_size_bytes is not None:
        gauge(
            "kitward_database_wal_size_bytes",
            "Write-ahead log size in bytes; sustained growth means checkpoints "
            "are not keeping up. Absent when the WAL cannot be inspected.",
            [({}, wal_size_bytes)],
        )
    gauge(
        "kitward_foreign_key_violations",
        "Foreign key violations reported by the health check.",
        [({}, snapshot["foreign_key_violations"])],
    )
    gauge(
        "kitward_overdue_rentals",
        "Rentals out past their due time.",
        [({}, snapshot["overdue_rentals"])],
    )
    gauge(
        "kitward_maintenance_due",
        "Assets due for service by meter interval.",
        [({}, snapshot["maintenance_due"])],
    )
    gauge(
        "kitward_entity_records",
        "Records per entity table.",
        [({"entity": entity}, int(snapshot["counts"].get(entity, 0))) for entity in _COUNT_TABLES],
    )
    # 0 ok, 1 warning, 2 degraded; an unrecognised status reads as
    # degraded so a renamed status cannot silently alert as healthy.
    status_values = {"ok": 0, "warning": 1, "degraded": 2}
    gauge(
        "kitward_health_check_status",
        "Health check status by check: 0 ok, 1 warning, 2 degraded.",
        [
            ({"check": check["name"]}, status_values.get(check["status"], 2))
            for check in snapshot["checks"]
        ],
    )
    for key, table, _statuses in _STATUS_TABLES:
        samples = [({"status": status}, int(total)) for status, total in report[key].items()]
        gauge(f"kitward_{table}", f"{table.replace('_', ' ').title()} by status.", samples)
    for key in ("charges_cents", "payments_cents", "balance_cents", "deposits_held_cents"):
        help_text = f"Total {key.removesuffix('_cents').replace('_', ' ')} in cents."
        gauge(f"kitward_{key}", help_text, [({}, int(report[key]))])
    return "\n".join(lines) + "\n"
