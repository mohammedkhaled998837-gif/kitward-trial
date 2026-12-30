"""Independent review of the deposit-method refund cap.

Hand figures, worked before running: a generator at 30.00 a day for
two days plus 15.00 damage charges 75.00, with 90.00 deposit held.
Paying the 75.00 in cash leaves no applied deposit, so correcting it
by method "deposit" -- in any spelling -- must refuse and write no
row. Correcting 20.00 of the cash and paying that 20.00 from the
deposit applies 20.00 and leaves 70.00 refundable. Refunding the
70.00, then correcting 7.00 of the applied part by deposit, leaves
13.00 applied, 7.00 due and 7.00 refundable again; refunding that
7.00 leaves nothing refundable. Another customer cannot touch the
rental, and a deposit-method correction naming no rental cannot
release this rental's applied 13.00 into nowhere. Paying 20.00 cash
against the 7.00 due makes 13.00 credit; an ordinary 13.00 refund
by method "deposit" still must refuse, because it releases no
applied deposit. The honest 13.00 payment correction by deposit
brings the balance to 0.00, applied to 0.00 and refundable custody
back to 13.00. Refunding it makes custody refunds 70.00 + 7.00 +
13.00 = the 90.00 held, exactly once.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    Capsys,
    add_customer_cli,
    checkout_cli,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    pay_rental_cli,
    refund_deposit_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
    show_rental_cli,
)


@pytest.fixture()
def db(tmp_path: Path) -> str:
    return str(tmp_path / "kitward.db")


def _refused(db: str, capsys: Capsys, *args: str) -> dict[str, Any]:
    code, document = run_cli_json(db, capsys, *args)
    assert code != 0, (args, document)
    assert isinstance(document, dict)
    return document


def _position(db: str, capsys: Capsys, rental_id: str) -> tuple[int, int, int, int]:
    statement = show_rental_cli(db, capsys, rental_id)
    return (
        int(statement["balance_cents"]),
        int(statement["deposit_applied_cents"]),
        int(statement["deposit_remaining_cents"]),
        len(statement["payments"]),
    )


def test_deposit_method_refund_releases_only_this_rentals_applied_part(
    db: str, capsys: Capsys
) -> None:
    seed_cli(
        db,
        capsys,
        assets=(("GEN-1", "Generator", "30.00", "90.00", "600.00"),),
        credit_limit="500.00",
    )
    add_customer_cli(db, capsys, "CUST-2", "Other Customer", credit_limit="500.00")
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-01-05T09:00:00Z", "2026-01-07T09:00:00Z", "GEN-1"
    )
    reservation_id = str(reservation["id"])
    confirm_reservation_cli(db, capsys, reservation_id)
    rental = checkout_cli(
        db, capsys, reservation_id, at="2026-01-05T09:00:00Z", deposit_held="90.00"
    )
    rental_id = str(rental["id"])
    return_rental_cli(db, capsys, rental_id, at="2026-01-07T09:00:00Z", damage="15.00")
    assert _position(db, capsys, rental_id) == (7_500, 0, 9_000, 1)

    pay_rental_cli(db, capsys, "CUST-1", rental_id, "75.00", "cash")
    assert _position(db, capsys, rental_id) == (0, 0, 9_000, 2)
    for method in (" Deposit ", "DEPOSIT"):
        refused = _refused(
            db,
            capsys,
            "rental",
            "pay",
            "--customer",
            "CUST-1",
            "--amount",
            "75.00",
            "--kind",
            "refund",
            "--rental",
            rental_id,
            "--method",
            method,
            "--note",
            "payment correction",
        )
        assert refused["error"] == "refund_exceeds_applied_deposit"
        assert _position(db, capsys, rental_id) == (0, 0, 9_000, 2)

    pay_rental_cli(
        db,
        capsys,
        "CUST-1",
        rental_id,
        "20.00",
        "cash",
        kind="refund",
        note="payment correction",
    )
    pay_rental_cli(db, capsys, "CUST-1", rental_id, "20.00", " DePoSiT ")
    assert _position(db, capsys, rental_id) == (0, 2_000, 7_000, 4)
    refund_deposit_cli(db, capsys, rental_id, "70.00", method="cash")
    assert _position(db, capsys, rental_id) == (0, 2_000, 0, 5)

    refused = _refused(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "20.01",
        "--kind",
        "refund",
        "--rental",
        rental_id,
        "--method",
        "DEPOSIT",
        "--note",
        "payment correction",
    )
    assert refused["error"] == "refund_exceeds_applied_deposit"
    assert _position(db, capsys, rental_id) == (0, 2_000, 0, 5)

    pay_rental_cli(
        db,
        capsys,
        "CUST-1",
        rental_id,
        "7.00",
        " deposit ",
        kind="refund",
        note="payment correction",
    )
    assert _position(db, capsys, rental_id) == (700, 1_300, 700, 6)
    refund_deposit_cli(db, capsys, rental_id, "7.00", method="cash")
    assert _position(db, capsys, rental_id) == (700, 1_300, 0, 7)

    refused = _refused(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-2",
        "--amount",
        "13.00",
        "--kind",
        "refund",
        "--rental",
        rental_id,
        "--method",
        "deposit",
        "--note",
        "payment correction",
    )
    assert refused["error"] == "rental_customer_mismatch"
    assert _position(db, capsys, rental_id) == (700, 1_300, 0, 7)
    assert customer_balance_cli(db, capsys, "CUST-2")["balance_cents"] == 0

    refused = _refused(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "13.00",
        "--kind",
        "refund",
        "--method",
        "deposit",
        "--note",
        "payment correction",
    )
    assert refused["error"] == "rental_required"
    assert _position(db, capsys, rental_id) == (700, 1_300, 0, 7)

    pay_rental_cli(db, capsys, "CUST-1", rental_id, "20.00", "cash")
    assert _position(db, capsys, rental_id) == (-1_300, 1_300, 0, 8)
    refused = _refused(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "13.00",
        "--kind",
        "refund",
        "--rental",
        rental_id,
        "--method",
        "deposit",
        "--note",
        "goodwill",
    )
    assert refused["error"] == "bad_choice"
    assert _position(db, capsys, rental_id) == (-1_300, 1_300, 0, 8)

    pay_rental_cli(
        db,
        capsys,
        "CUST-1",
        rental_id,
        "13.00",
        "deposit",
        kind="refund",
        note="payment correction",
    )
    assert _position(db, capsys, rental_id) == (0, 0, 1_300, 9)
    refund_deposit_cli(db, capsys, rental_id, "13.00", method="cash")
    assert _position(db, capsys, rental_id) == (0, 0, 0, 10)
    statement = show_rental_cli(db, capsys, rental_id)
    custody_refunds = sum(
        int(row["amount_cents"])
        for row in statement["payments"]
        if str(row["note"]).lower().startswith("deposit refund")
    )
    assert custody_refunds == 9_000
