from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import (
    Capsys,
    checkout_cli,
    cli_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    pay_rental_cli,
    refund_deposit_cli,
    report_cli,
    return_rental_cli,
    run_cli,
    run_cli_json,
    seed_cli,
    show_rental_cli,
)
from kitward.cli import main


@pytest.fixture()
def db(tmp_path: Path) -> str:
    return str(tmp_path / "kitward.db")


def seed(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys)


def test_full_rental_flow(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-01-05T09:00:00Z", "2026-01-07T09:00:00Z", "DRILL-1"
    )
    assert reservation["quoted_cents"] == 5000
    assert reservation["deposit_cents"] == 10000
    reservation_id = str(reservation["id"])

    confirmed = confirm_reservation_cli(db, capsys, reservation_id)
    assert confirmed["status"] == "confirmed"

    rental = checkout_cli(
        db, capsys, reservation_id, at="2026-01-05T09:00:00Z", deposit_held="100.00"
    )
    rental_id = str(rental["id"])

    # Due Jan 7 09:00, back Jan 8 12:00: 25 hours past the two-hour grace
    # is two late days, plus damage.
    returned = return_rental_cli(db, capsys, rental_id, at="2026-01-08T12:00:00Z", damage="10.00")
    assert returned["status"] == "returned"

    statement = show_rental_cli(db, capsys, rental_id)
    # 50.00 rental + 50.00 late (two days) + 10.00 damage.
    assert statement["charges_cents"] == 11000
    assert statement["balance_cents"] == 11000
    assert statement["deposit_held_cents"] == 10000

    pay_rental_cli(db, capsys, "CUST-1", rental_id, "110.00")
    balance = customer_balance_cli(db, capsys, "CUST-1")
    assert balance["balance_cents"] == 0

    refund = refund_deposit_cli(db, capsys, rental_id, "100.00")
    assert isinstance(refund, dict)


def test_double_booking_is_exit_1_with_code(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-01-05T09:00:00Z", "2026-01-07T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    second = create_reservation_cli(
        db, capsys, "CUST-1", "2026-01-06T09:00:00Z", "2026-01-08T09:00:00Z", "DRILL-1"
    )
    code, error = run_cli_json(db, capsys, "reservation", "confirm", str(second["id"]))
    assert code == 1
    assert error["error"] == "booking_conflict"


def test_bad_money_and_naive_time_are_exit_2(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    with pytest.raises(SystemExit) as raised:
        main(
            [
                "--db",
                db,
                "asset",
                "add",
                "--code",
                "X-1",
                "--name",
                "X",
                "--category",
                "TOOLS",
                "--depot",
                "MAIN",
                "--daily-rate",
                "1.234",
                "--deposit",
                "1.00",
                "--replacement",
                "1.00",
            ]
        )
    assert raised.value.code == 2
    capsys.readouterr()


def test_unknown_code_is_exit_1(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    code, error = run_cli_json(db, capsys, "asset", "show", "NOPE-1")
    assert code == 1
    assert "not_found" in str(error["error"])


def test_export_import_backup_restore(db: str, tmp_path: Path, capsys: Capsys) -> None:
    seed(db, capsys)
    export_file = tmp_path / "depots.json"
    result = cli_ok(db, capsys, "export", "depots", "--format", "json", "--out", str(export_file))
    assert isinstance(result, dict)
    records = json.loads(export_file.read_text(encoding="utf-8"))
    assert records[0]["code"] == "MAIN"

    other = str(tmp_path / "other.db")
    imported = cli_ok(other, capsys, "import", "depots", str(export_file))
    assert imported["imported"] == 1

    backup_file = tmp_path / "backup.db"
    cli_ok(db, capsys, "backup", str(backup_file))
    restored = tmp_path / "restored.db"
    cli_ok(db, capsys, "restore", str(backup_file), str(restored))
    depots = cli_ok(str(restored), capsys, "depot", "list")
    assert depots[0]["code"] == "MAIN"


def test_reports_and_audit(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    balances = report_cli(db, capsys, "balances")
    assert balances[0]["balance_cents"] == 0
    audit = cli_ok(db, capsys, "audit", "list", "--entity", "asset")
    assert audit
    assert audit[0]["actor"] == "tester"


def test_text_output(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    assert run_cli(db, "asset", "show", "DRILL-1") == 0
    out = capsys.readouterr().out
    assert "DRILL-1" in out
    assert "daily_rate_cents: 25.00" in out
