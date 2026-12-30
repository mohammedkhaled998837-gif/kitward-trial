"""Money-seven cases through the CLI, hand figures in exact cents.

Case 1: a 50.00 charge paid with 65.00 leaves 15.00 overpaid; refunding
that 15.00 settles to zero, and asking for it again is refused, so the
refunded money cannot settle the invoice a second time.
Case 2/5: a checkout at exactly 2026-02-01T00:00:00Z puts its 50.00
charge in February only; January closes at zero.
"""

from __future__ import annotations

from conftest import (
    Capsys,
    checkout_cli,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    pay_rental_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
)


def _hire(db: str, capsys: Capsys, starts: str, ends: str) -> str:
    seed_cli(db, capsys)
    reservation = create_reservation_cli(db, capsys, "CUST-1", starts, ends, "DRILL-1")
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(db, capsys, str(reservation["id"]), at=starts, deposit_held="100.00")
    return_rental_cli(db, capsys, str(rental["id"]), at=ends)
    return str(rental["id"])


def test_overpaid_refund_cannot_be_paid_twice(db: str, capsys: Capsys) -> None:
    rental_id = _hire(db, capsys, "2026-01-05T09:00:00Z", "2026-01-07T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-1", rental_id, "65.00", "card")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == -1_500
    code, _ = run_cli_json(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "15.00",
        "--kind",
        "refund",
        "--rental",
        rental_id,
    )
    assert code == 0
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0
    code, document = run_cli_json(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "15.00",
        "--kind",
        "refund",
        "--rental",
        rental_id,
    )
    assert code == 1
    assert document["error"] == "refund_exceeds_payments"
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0


def test_month_boundary_charge_counts_in_one_month(db: str, capsys: Capsys) -> None:
    _hire(db, capsys, "2026-02-01T00:00:00Z", "2026-02-03T00:00:00Z")
    code, january = run_cli_json(
        db,
        capsys,
        "report",
        "statement",
        "CUST-1",
        "--from",
        "2026-01-01T00:00:00Z",
        "--to",
        "2026-02-01T00:00:00Z",
    )
    assert code == 0
    assert january["lines"] == []
    assert january["closing_balance_cents"] == 0
    code, february = run_cli_json(
        db,
        capsys,
        "report",
        "statement",
        "CUST-1",
        "--from",
        "2026-02-01T00:00:00Z",
        "--to",
        "2026-03-01T00:00:00Z",
    )
    assert code == 0
    charges = [line for line in february["lines"] if line["kind"] == "rental"]
    assert [(line["at"], line["amount_cents"]) for line in charges] == [
        ("2026-02-01T00:00:00Z", 5_000)
    ]
    assert february["closing_balance_cents"] == 5_000
