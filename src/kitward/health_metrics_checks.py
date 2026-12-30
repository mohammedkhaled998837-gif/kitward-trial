"""Health checks for Kitward.

This is the check layer behind :mod:`kitward.health_metrics`:
:func:`health_check` backs the ``kitward health`` command (exit 0
when ``ok``, exit 1 when ``degraded``). A health check answers
``degraded`` about a broken database, never crashes on it: every
query is guarded and a failure becomes a reason with a zeroed
value. Read-only set-based SQL.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kitward.store import MIGRATIONS, Store, utc_now
from kitward.timeparse import format_instant

__all__ = [
    "CHECK_NAMES",
    "COUNT_TABLES",
    "health_check",
    "scalar",
]


# Entity tables counted in the health result, in report order.
COUNT_TABLES = (
    "depots",
    "customers",
    "categories",
    "assets",
    "kits",
    "reservations",
    "rentals",
    "maintenance_orders",
    "inspections",
    "transfers",
    "charges",
    "payments",
    "audit_log",
)

# Named checks in report order; the Prometheus exposition encodes
# their status as 0 ok, 1 warning, 2 degraded.
CHECK_NAMES = (
    "integrity",
    "foreign_keys",
    "schema_version",
    "database_file",
    "database_writable",
    "overdue_rentals",
    "maintenance_due",
)


def scalar(store: Store, sql: str, params: tuple[Any, ...] = ()) -> int:
    row = store.fetch_one(sql, params)
    assert row is not None  # aggregate queries always return one row
    value = next(iter(row.values()))
    if type(value) is not int:
        # A hand-made table can make an aggregate answer text or a
        # float; refuse to coerce it into a plausible-looking count.
        raise ValueError("aggregate answer is not an integer")
    return value


def health_check(store: Store) -> dict[str, Any]:
    """Health check behind ``kitward health``: ``ok`` only when every
    hard check passes (integrity, foreign keys enforced with no
    violations, latest schema, file present, owner-only, writable and
    in WAL mode), else ``degraded`` with ``reasons``; details under
    ``checks``. Overdue rentals and maintenance due are warnings in
    ``checks`` and never degrade the status on their own."""
    # A health check must answer "degraded" about a broken database,
    # never crash on it: every query below is guarded and a failure
    # becomes a reason with a zeroed value.
    query_reasons: list[str] = []

    def guarded(label: str, fallback: Any, run: Callable[[], Any]) -> Any:
        try:
            return run()
        except (sqlite3.Error, ValueError, TypeError, OverflowError) as exc:
            # ValueError/TypeError cover hand-made tables whose values
            # have the wrong type; the message never renders the value.
            query_reasons.append(f"{label} could not be read: {exc}")
            return fallback

    integrity = guarded("integrity check", "unreadable", store.integrity_check)
    foreign_key_violations = guarded(
        "foreign key check", 0, lambda: len(store.fetch_all("PRAGMA foreign_key_check"))
    )

    def read_applied_migrations() -> set[int]:
        applied: set[int] = set()
        for row in store.fetch_all("SELECT version FROM schema_migrations"):
            if type(row["version"]) is not int:
                # A hand-made table can hold text/floats/NULL; never
                # coerce, and never render the offending value.
                raise ValueError("migration version is not an integer")
            applied.add(row["version"])
        return applied

    applied_migrations = guarded("schema migrations", set(), read_applied_migrations)
    expected_migrations = {version for version, _ in MIGRATIONS}
    schema_version = max(applied_migrations, default=0)
    latest_schema = max(expected_migrations)
    foreign_keys_enforced = guarded(
        "foreign key enforcement",
        None,
        lambda: scalar(store, "PRAGMA foreign_keys"),
    )

    def read_journal_mode() -> str:
        row = store.fetch_one("PRAGMA journal_mode")
        if row is None or not isinstance(row["journal_mode"], str):
            raise ValueError("journal mode is not text")
        return row["journal_mode"].lower()

    journal_mode = guarded("journal mode", "", read_journal_mode)
    # Table names come only from the constant tuple above.
    counts_query = " UNION ALL ".join(
        f"SELECT '{table}' AS entity, COUNT(*) AS total FROM {table}"  # noqa: S608
        for table in COUNT_TABLES
    )

    def read_counts() -> dict[str, int]:
        read: dict[str, int] = {}
        for row in store.fetch_all(counts_query):
            if type(row["total"]) is not int:
                raise ValueError("entity count is not an integer")
            read[str(row["entity"])] = row["total"]
        return read

    counts = guarded("entity counts", dict.fromkeys(COUNT_TABLES, 0), read_counts)
    overdue_rentals = guarded(
        "overdue rentals",
        0,
        lambda: scalar(
            store,
            "SELECT COUNT(*) AS total FROM rentals WHERE status = 'out' AND due_at < ?",
            (format_instant(utc_now()),),
        ),
    )
    maintenance_due = guarded(
        "maintenance due",
        0,
        lambda: scalar(
            store,
            "SELECT COUNT(*) AS total FROM assets "
            "WHERE service_interval_hours IS NOT NULL "
            "AND status NOT IN ('retired', 'lost') "
            "AND meter_hours - last_service_meter >= service_interval_hours",
        ),
    )

    reasons: list[str] = list(query_reasons)
    if integrity != "ok":
        reasons.append(f"integrity check reported: {integrity}")
    if foreign_key_violations:
        reasons.append(f"{foreign_key_violations} foreign key violation(s)")
    if foreign_keys_enforced == 0:
        # No violation is visible, but this connection would not
        # refuse one either; that handle is not healthy.
        reasons.append("foreign key enforcement is off on this connection")
    if schema_version != latest_schema:
        reasons.append(f"schema version {schema_version} is not the latest {latest_schema}")
    elif applied_migrations != expected_migrations:
        # MAX(version) alone would call a database with a missing
        # middle migration fully applied.
        missing = sorted(expected_migrations - applied_migrations)
        reasons.append(f"applied migrations are missing version(s) {missing}")

    if str(store.path) == ":memory:":
        size_bytes = 0
        file_status, file_detail = "ok", "in-memory database"
        writable_status, writable_detail = "ok", "in-memory database"
    else:
        # A directory (or anything else) sitting at the database path is
        # not a database file, however healthy the open connection to a
        # since-unlinked inode still looks; inspection failures degrade
        # the answer instead of crashing the health check.
        try:
            is_file = store.path.is_file()
            exists = store.path.exists()
            file_stat = store.path.stat() if is_file else None
            size_bytes = file_stat.st_size if file_stat is not None else 0
        except OSError:
            is_file, exists, size_bytes, file_stat = False, True, 0, None
            file_detail = f"database file could not be inspected: {store.path}"
        else:
            file_detail = ""
        if is_file:
            file_status, file_detail = "ok", f"{size_bytes} bytes at {store.path}"
            # The file is the security boundary and is created
            # owner-only; loosening it (or a WAL sidecar holding the
            # same data) after open degrades health instead of
            # staying silently ok.
            # Permission bits are only meaningful where the platform
            # reports an effective user. Windows has no os.geteuid and
            # its mode bits always read 0666, so checking them there
            # would degrade health permanently; the checks list says
            # plainly that permissions were not checked instead.
            exposed: list[tuple[str, Path, int]] = []
            if (
                hasattr(os, "geteuid")
                and file_stat is not None
                and stat.S_IMODE(file_stat.st_mode) & 0o077
            ):
                exposed.append(("database file", store.path, stat.S_IMODE(file_stat.st_mode)))
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{store.path}{suffix}")
                try:
                    sidecar_stat = sidecar.stat()
                except FileNotFoundError:
                    continue
                except OSError:
                    reasons.append(f"database sidecar could not be inspected: {sidecar}")
                    file_status = "degraded"
                    continue
                if (
                    hasattr(os, "geteuid")
                    and stat.S_ISREG(sidecar_stat.st_mode)
                    and stat.S_IMODE(sidecar_stat.st_mode) & 0o077
                ):
                    exposed.append(
                        ("database sidecar", sidecar, stat.S_IMODE(sidecar_stat.st_mode))
                    )
            for label, exposed_path, mode in exposed:
                reasons.append(
                    f"{label} is group/world accessible (mode {mode:04o}): {exposed_path}"
                )
                file_status = "degraded"
            if journal_mode and journal_mode != "wal":
                # Store.open asks for WAL; anything else means the
                # file fell back (or was switched) and crash recovery
                # no longer matches the runbook's assumptions.
                reasons.append(f"journal mode is {journal_mode}, not wal")
                file_status = "degraded"
            if os.access(store.path, os.W_OK) and os.access(store.path.parent, os.W_OK):
                writable_status = "ok"
                writable_detail = "database file and directory are writable"
            else:
                writable_status = "degraded"
                writable_detail = f"database file or directory is not writable: {store.path}"
                reasons.append(writable_detail)
        else:
            if not file_detail:
                file_detail = (
                    f"database path is not a file: {store.path}"
                    if exists
                    else f"database file is missing: {store.path}"
                )
            file_status = "degraded"
            writable_status, writable_detail = "degraded", file_detail
            reasons.append(file_detail)

    def check(name: str, status: str, detail: str) -> dict[str, str]:
        return {"name": name, "status": status, "detail": detail}

    checks = [
        check("integrity", "ok" if integrity == "ok" else "degraded", integrity),
        check(
            "foreign_keys",
            "ok" if foreign_key_violations == 0 and foreign_keys_enforced == 1 else "degraded",
            f"enforcement off on this connection; {foreign_key_violations} violation(s)"
            if foreign_keys_enforced == 0
            else f"{foreign_key_violations} violation(s)",
        ),
        check(
            "schema_version",
            "ok" if applied_migrations == expected_migrations else "degraded",
            f"version {schema_version} of {latest_schema}",
        ),
        check("database_file", file_status, file_detail),
        check("database_writable", writable_status, writable_detail),
        check(
            "overdue_rentals",
            "warning" if overdue_rentals else "ok",
            f"{overdue_rentals} rental(s) out past due",
        ),
        check(
            "maintenance_due",
            "warning" if maintenance_due else "ok",
            f"{maintenance_due} asset(s) due for service",
        ),
    ]

    if not hasattr(os, "geteuid"):
        checks.append(
            check(
                "file_permissions",
                "ok",
                "file permissions not checked on this platform",
            )
        )

    return {
        "status": "degraded" if reasons else "ok",
        "reasons": reasons,
        "checks": checks,
        "integrity": integrity,
        "foreign_key_violations": foreign_key_violations,
        "schema_version": schema_version,
        "database_path": str(store.path),
        "database_size_bytes": size_bytes,
        "counts": counts,
        "overdue_rentals": overdue_rentals,
        "maintenance_due": maintenance_due,
    }
