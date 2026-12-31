"""Failure injection: a crash mid-write must leave no partial state.

Each test installs a SQLite trigger that aborts at the last possible
moment of a multi-row operation -- the audit insert, after the domain
rows have already been written inside the transaction -- and then
asserts that every table and status is exactly as it was before the
attempt, and that retrying after the fault is removed succeeds. A
trigger abort stands in for a disk-full or I/O failure at commit time
without filling a disk.

The environment tests at the end pin the CLI contract for a database
that cannot be used at all: a typed error and exit status 2, never a
traceback (see kitward.errors).
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from conftest import UTC, Capsys
from kitward import bookings, claims, customers, ledger, recurring, registry, rentals, transfers
from kitward.cli import main
from kitward.errors import EnvironmentError_
from kitward.store import Store

START = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)
TABLES = (
    "reservations",
    "reservation_lines",
    "rentals",
    "charges",
    "payments",
    "transfers",
    "claims",
    "audit_log",
)


def counts(store: Store) -> dict[str, int]:
    return {
        table: int(store.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"])  # noqa: S608
        for table in TABLES
    }


def audit_actions(store: Store) -> list[str]:
    rows = store.fetch_all("SELECT action FROM audit_log ORDER BY id")
    return [str(row["action"]) for row in rows]


def abort_on_audit(store: Store, action: str) -> None:
    """Fail the audit insert for ``action``: the operation's last write."""
    store.connection.execute(
        "CREATE TRIGGER injected_failure BEFORE INSERT ON audit_log "
        f"WHEN NEW.action = '{action}' "
        "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
    )


def clear_fault(store: Store) -> None:
    store.connection.execute("DROP TRIGGER injected_failure")


@pytest.fixture()
def seeded(store: Store) -> Store:
    registry.add_depot(store, "tester", "MAIN", "Main depot")
    registry.add_depot(store, "tester", "EAST", "East depot")
    registry.add_category(store, "tester", "TOOLS", "Tools")
    customers.add_customer(store, "tester", "CUST-1", "Alpha Builders")
    registry.add_asset(
        store,
        "tester",
        "GEN-1",
        "Generator 5kW",
        "TOOLS",
        "MAIN",
        daily_rate_cents=10000,
        deposit_cents=50000,
        replacement_cents=900000,
    )
    return store


def confirmed_reservation(store: Store) -> int:
    draft = bookings.create_reservation(
        store, "tester", "CUST-1", START, START + timedelta(days=2), asset_codes=["GEN-1"]
    )
    bookings.confirm_reservation(store, "tester", int(draft["id"]))
    return int(draft["id"])


def checked_out_rental(store: Store) -> int:
    reservation_id = confirmed_reservation(store)
    rental = rentals.checkout(store, "tester", reservation_id, START, deposit_held_cents=50000)
    return int(rental["id"])


def test_checkout_abort_rolls_back_rental_charge_deposit_and_status(seeded: Store) -> None:
    reservation_id = confirmed_reservation(seeded)
    before = counts(seeded)
    abort_on_audit(seeded, "rental.checkout")
    with pytest.raises(EnvironmentError_, match="injected failure"):
        rentals.checkout(seeded, "tester", reservation_id, START, deposit_held_cents=50000)
    # No rental, no quoted charge, no deposit payment, no audit row,
    # and the reservation is still confirmed rather than fulfilled.
    assert counts(seeded) == before
    assert "rental.checkout" not in audit_actions(seeded)
    assert bookings.get_reservation(seeded, reservation_id)["status"] == "confirmed"
    clear_fault(seeded)
    rental = rentals.checkout(seeded, "tester", reservation_id, START, deposit_held_cents=50000)
    assert rental["status"] == "out"
    after = counts(seeded)
    assert after["rentals"] == before["rentals"] + 1
    assert after["charges"] == before["charges"] + 1
    assert after["payments"] == before["payments"] + 1


def test_payment_abort_rolls_back_payment_and_balance(seeded: Store) -> None:
    checked_out_rental(seeded)
    before = counts(seeded)
    balance_before = ledger.customer_balance_cents(seeded, "CUST-1")
    abort_on_audit(seeded, "payment.record")
    with pytest.raises(EnvironmentError_, match="injected failure"):
        ledger.record_payment(seeded, "tester", "CUST-1", 20000)
    assert counts(seeded) == before
    assert ledger.customer_balance_cents(seeded, "CUST-1") == balance_before
    clear_fault(seeded)
    ledger.record_payment(seeded, "tester", "CUST-1", 20000)
    assert ledger.customer_balance_cents(seeded, "CUST-1") == balance_before - 20000


def test_transfer_receive_abort_keeps_asset_at_origin(seeded: Store) -> None:
    planned = transfers.plan_transfer(
        seeded, "tester", "GEN-1", "EAST", START, START + timedelta(days=1)
    )
    transfers.dispatch_transfer(seeded, "tester", int(planned["id"]))
    before = counts(seeded)
    abort_on_audit(seeded, "transfer.receive")
    with pytest.raises(EnvironmentError_, match="injected failure"):
        transfers.receive_transfer(seeded, "tester", int(planned["id"]))
    assert counts(seeded) == before
    assert transfers.list_transfers(seeded)[0]["status"] == "in_transit"
    assert registry.get_asset(seeded, "GEN-1")["depot_code"] == "MAIN"
    clear_fault(seeded)
    received = transfers.receive_transfer(seeded, "tester", int(planned["id"]))
    assert received["status"] == "received"
    assert registry.get_asset(seeded, "GEN-1")["depot_code"] == "EAST"


def test_claim_settle_abort_rolls_back_credit_and_status(seeded: Store) -> None:
    rental_id = checked_out_rental(seeded)
    claim = claims.open_claim(seeded, "tester", rental_id, "GEN-1", 80000)
    claims.assess_claim(seeded, "tester", int(claim["id"]), 62500)
    claims.approve_claim(seeded, "tester", int(claim["id"]))
    before = counts(seeded)
    balance_before = ledger.customer_balance_cents(seeded, "CUST-1")
    abort_on_audit(seeded, "claim.settle")
    with pytest.raises(EnvironmentError_, match="injected failure"):
        claims.settle_claim(seeded, "tester", int(claim["id"]), taxable=True)
    # The negative damage credit was inserted before the audit row;
    # it must not survive the abort, and the claim stays approved.
    assert counts(seeded) == before
    settled = claims.get_claim(seeded, int(claim["id"]))
    assert settled["status"] == "approved"
    assert settled["settled_at"] is None
    assert ledger.customer_balance_cents(seeded, "CUST-1") == balance_before
    clear_fault(seeded)
    result = claims.settle_claim(seeded, "tester", int(claim["id"]), taxable=True)
    assert result["status"] == "settled"
    assert ledger.customer_balance_cents(seeded, "CUST-1") == balance_before - 62500


def test_series_expand_abort_on_third_occurrence_rolls_back_all(seeded: Store) -> None:
    before = counts(seeded)
    # Abort the third occurrence's reservation insert, after the first
    # two occurrences (rows, lines and audit entries) are written.
    seeded.connection.execute(
        "CREATE TRIGGER injected_failure BEFORE INSERT ON reservations "
        "WHEN NEW.note LIKE '%occurrence 3 of 4%' "
        "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
    )
    with pytest.raises(EnvironmentError_, match="injected failure"):
        recurring.expand_series(
            seeded,
            "tester",
            "CUST-1",
            ["GEN-1"],
            [],
            START,
            duration_hours=26,
            occurrences=4,
            interval_days=7,
        )
    assert counts(seeded) == before
    clear_fault(seeded)
    created = recurring.expand_series(
        seeded,
        "tester",
        "CUST-1",
        ["GEN-1"],
        [],
        START,
        duration_hours=26,
        occurrences=4,
        interval_days=7,
    )
    assert len(created) == 4
    after = counts(seeded)
    assert after["reservations"] == before["reservations"] + 4
    assert after["reservation_lines"] == before["reservation_lines"] + 4


# ---------------------------------------------------------------------------
# Unusable database environment through the CLI
# ---------------------------------------------------------------------------


def test_database_path_that_is_a_directory_is_a_typed_error(tmp_path: Path, capsys: Capsys) -> None:
    code = main(["--db", str(tmp_path), "--actor", "tester", "init"])
    assert code == 2
    assert "error [db_open]" in capsys.readouterr().err


def test_corrupted_database_file_is_a_typed_error_not_a_traceback(
    tmp_path: Path, capsys: Capsys
) -> None:
    bad = tmp_path / "corrupt.db"
    bad.write_bytes(b"this is not a sqlite database at all" * 20)
    code = main(["--db", str(bad), "--actor", "tester", "doctor"])
    assert code == 2
    assert "error [" in capsys.readouterr().err


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores file permission bits, so a read-only file stays writable",
)
def test_read_only_database_file_is_a_typed_error_not_a_traceback(
    tmp_path: Path, capsys: Capsys
) -> None:
    db = tmp_path / "kitward.db"
    with Store.open(db) as store:
        registry.add_depot(store, "tester", "MAIN", "Main depot")
    for path in tmp_path.iterdir():
        path.chmod(0o444)
    tmp_path.chmod(0o555)
    try:
        code = main(
            [
                "--db",
                str(db),
                "--actor",
                "tester",
                "depot",
                "add",
                "--code",
                "EAST",
                "--name",
                "East depot",
            ]
        )
    finally:
        tmp_path.chmod(0o755)
        for path in tmp_path.iterdir():
            path.chmod(0o644)
    assert code == 2
    assert "error [" in capsys.readouterr().err


def test_write_refused_mid_transaction_is_a_typed_error_not_a_traceback(
    tmp_path: Path, capsys: Capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows shape of the read-only database above: the directory
    # stays writable (its chmod is a no-op there), so the database
    # opens and only the write itself is refused, mid-transaction.
    # Simulate that refusal with an authorizer denying the INSERT;
    # the user must see the program's typed error, not a raw
    # sqlite3.OperationalError traceback.
    db = tmp_path / "kitward.db"
    with Store.open(db) as store:
        registry.add_depot(store, "tester", "MAIN", "Main depot")
    real_open = Store.open.__func__  # type: ignore[attr-defined]

    def windows_open(cls: type[Store], path: str | Path) -> Store:
        store = real_open(cls, path)

        def deny_insert(
            action: int,
            table: str | None,
            _column: str | None,
            _db: str | None,
            _trigger: str | None,
        ) -> int:
            if action == sqlite3.SQLITE_INSERT and table == "depots":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        store.connection.set_authorizer(deny_insert)
        return store

    monkeypatch.setattr(Store, "open", classmethod(windows_open))
    code = main(
        [
            "--db",
            str(db),
            "--actor",
            "tester",
            "depot",
            "add",
            "--code",
            "EAST",
            "--name",
            "East depot",
        ]
    )
    assert code == 2
    assert "error [db_transaction]" in capsys.readouterr().err
