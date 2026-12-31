"""A customer file from a branch build must upgrade to main.

Several feature branches each shipped their own migration 11; on main
they were renumbered 11-16. A database that applied one branch's 11
(e.g. damage-waiver columns) has version 11 recorded, so main must
still add its own 11 (rental_line_returns) and must not fail re-adding
the waiver columns at 12.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from kitward.store import Store


def _branch_database(path: Path) -> None:
    with Store.open(path) as store:
        store.connection.execute(
            "INSERT INTO depots(code, name, created_at) "
            "VALUES ('MAIN', 'Main', '2026-01-01T00:00:00Z')"
        )
    # Rewind to a branch build: version 11 recorded, waiver columns
    # present, main's later tables absent.
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM schema_migrations WHERE version > 11")
    conn.execute("DROP TABLE rental_line_returns")
    conn.execute("DROP TABLE rental_swaps")
    conn.execute("DROP TABLE turnaround_queue")
    conn.execute("DROP TABLE rental_fuel_levels")
    conn.execute("DROP TABLE spare_part_issues")
    conn.execute("DROP TABLE spare_parts")
    conn.execute("DROP TABLE trade_account_applications")
    conn.execute("DROP TABLE consumable_sales")
    conn.execute("DROP TABLE consumables")
    conn.execute("DROP TABLE cross_hires")
    conn.execute("DROP TABLE deposit_instalment_payments")
    conn.execute("DROP TABLE deposit_instalments")
    conn.execute("DROP TABLE deposit_instalment_plans")
    conn.commit()
    conn.close()


def test_branch_migration_11_database_upgrades_to_main(tmp_path: Path) -> None:
    path = tmp_path / "branch.db"
    _branch_database(path)
    with Store.open(path) as store:
        versions = [
            row[0]
            for row in store.connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ]
        tables = {
            row[0]
            for row in store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        depot = store.connection.execute("SELECT code FROM depots").fetchone()
    # 24 is rental_terms/rental_identity, the invoice freeze;
    # 25 adds rental_invoice_issued, the sent invoice's issue instant.
    assert versions == list(range(1, 26))
    assert "rental_terms" in tables
    assert "rental_identity" in tables
    assert "rental_invoice_issued" in tables
    assert "rental_line_returns" in tables
    assert "deposit_instalment_plans" in tables
    assert depot is not None and depot[0] == "MAIN"
