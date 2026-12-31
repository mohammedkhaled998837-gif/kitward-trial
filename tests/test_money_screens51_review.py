"""Non-author review of the forged applied-marker fix (pass 51).

Hand figures, worked before running. Drill 25.00 a day, booking
2026-02-10 to 05-13 charges 75.00, deposit held 100.00, returned on
time. Every spelling of the applied marker on a hand payment --
capitalised, padded, suffixed, cash or deposit method -- must refuse
by name and record nothing, through record_payment and through the
general insert_payment row path alike (the deposit-refund marker is
already refused in both). The real apply_deposit_to_balance of 75.00
then closes the balance, statement custody falls to 25.00, refunding
that 25.00 once leaves balance and custody both 0.00, and a second
refund refuses.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kitward import ledger
from kitward.errors import ValidationError
from kitward.store import Store
from money_screen_helpers import closing_of, returned_shop
from test_webui import Screen, rows


def _shop(tmp_path: Path) -> tuple[Screen, int, int]:
    screen, _base = returned_shop(tmp_path, "2026-02-10", "2026-02-13")
    rental_id = int(rows(screen.db_path, "SELECT MAX(id) FROM rentals")[0][0])
    customer_id = int(rows(screen.db_path, "SELECT id FROM customers WHERE code = 'CUST-1'")[0][0])
    return screen, rental_id, customer_id


def test_marker_spellings_and_row_path_refuse_then_real_apply(tmp_path: Path) -> None:
    screen, rental_id, customer_id = _shop(tmp_path)
    forged = [
        ("deposit", "Deposit Applied To Balance"),
        (" Deposit ", "  deposit applied to balance: rent"),
        ("cash", "deposit applied to balance!"),
        ("deposit", "DEPOSIT APPLIED TO BALANCE"),
    ]
    with Store.open(screen.db_path) as store:
        for method, note in forged:
            with pytest.raises(ValidationError) as caught:
                ledger.record_payment(
                    store,
                    "review",
                    "CUST-1",
                    7500,
                    rental_id=rental_id,
                    method=method,
                    note=note,
                )
            assert caught.value.code == "bad_choice"
        # The general row path must not forge it either.
        with pytest.raises(ValidationError) as caught:
            ledger.insert_payment(
                store,
                customer_id,
                rental_id,
                "payment",
                7500,
                "deposit",
                "deposit applied to balance",
            )
        assert caught.value.code == "bad_choice"
        # Nothing recorded beyond the checkout deposit row.
        assert rows(screen.db_path, "SELECT kind, amount_cents FROM payments") == [
            ("deposit", 10000)
        ]
        assert closing_of(screen) == (7500, 10000)

        # The real apply still writes marker plus custody twin.
        ledger.apply_deposit_to_balance(store, "review", rental_id, 7500)
        assert closing_of(screen) == (0, 2500)

        ledger.refund_deposit(store, "review", rental_id, 2500, method="cash")
        assert closing_of(screen) == (0, 0)
        with pytest.raises(Exception) as caught_refund:
            ledger.refund_deposit(store, "review", rental_id, 1, method="cash")
        assert getattr(caught_refund.value, "code", "") == "deposit_exceeded"
