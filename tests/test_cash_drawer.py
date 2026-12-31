"""End-of-day cash drawer reconciliation: counted vs recorded cash."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    Capsys,
    cli_ok,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    payment_row,
    raises_code,
    run_cli,
    run_cli_json,
)
from kitward import cash_drawer
from kitward.errors import EnvironmentError_, ValidationError
from kitward.store import Store

DAY = "2026-01-05"
CAIRO = "Africa/Cairo"  # UTC+2 in January: local midnight is 22:00Z


def _movement(
    store: Store,
    customer_id: int,
    kind: str,
    amount_cents: int,
    at: str,
    *,
    method: str = "",
    note: str = "",
    rental_id: int | None = None,
) -> None:
    payment_row(store, customer_id, rental_id, kind, amount_cents, at, note, method=method)


def _seed_day(store: Store) -> None:
    customer = insert_customer(store, "CUST-1")
    # 00:30 Cairo on the day, although still the previous UTC date.
    _movement(store, customer, "payment", 100, "2026-01-04T22:30:00Z", method="cash")
    _movement(store, customer, "payment", 7_500, "2026-01-05T08:00:00Z", method="Cash")
    # Checkout records a held deposit with no method.
    _movement(
        store, customer, "deposit", 10_000, "2026-01-05T09:00:00Z", note="deposit held at checkout"
    )
    _movement(store, customer, "refund", 2_000, "2026-01-05T12:00:00Z", method="cash")
    _movement(store, customer, "refund", 3_000, "2026-01-05T13:00:00Z", note="deposit refund")
    # Not drawer cash: card, a writeoff, and a deposit kept against the
    # balance (settlement leg plus its custody twin).
    _movement(store, customer, "payment", 9_999, "2026-01-05T14:00:00Z", method="card")
    _movement(store, customer, "writeoff", 4_000, "2026-01-05T15:00:00Z")
    _movement(store, customer, "payment", 1_500, "2026-01-05T16:00:00Z", method="deposit")
    _movement(
        store,
        customer,
        "refund",
        1_500,
        "2026-01-05T16:00:00Z",
        method="deposit",
        note="deposit applied to balance",
    )
    # Exactly local midnight at the end of the day: the next day's money.
    _movement(store, customer, "payment", 555, "2026-01-05T22:00:00Z", method="cash")


def test_balanced_day_in_the_clerks_timezone(store: Store) -> None:
    _seed_day(store)
    result = cash_drawer.reconcile_cash_drawer(
        store,
        day=DAY,
        tz=CAIRO,
        opening_cents=5_000,
        counts=cash_drawer.parse_count_specs(["100x1", "50.00x1", "20=1", "5x1", "1.00x1"]),
    )

    assert result["date"] == DAY
    assert result["timezone"] == CAIRO
    assert result["window_start_utc"] == "2026-01-04T22:00:00Z"
    assert result["window_end_utc"] == "2026-01-05T22:00:00Z"
    assert result["payments_in_cents"] == 7_600
    assert result["deposits_in_cents"] == 10_000
    assert result["refunds_out_cents"] == 2_000
    assert result["deposit_refunds_out_cents"] == 3_000
    assert result["expected_cents"] == 17_600
    assert result["counted_cents"] == 17_600
    assert result["variance_cents"] == 0
    assert result["balanced"] is True
    assert result["movement_count"] == 5
    # The blank-method deposit and its refund are counted, and named.
    assert result["method_unrecorded_count"] == 2
    assert result["method_unrecorded_net_cents"] == 7_000
    assert result["non_cash_excluded_count"] == 1
    assert result["non_cash_excluded_net_cents"] == 9_999
    assert result["writeoff_excluded_cents"] == 4_000
    assert result["deposit_applied_internal_cents"] == 1_500
    # Both deposit-method legs are totalled as excluded, none vanishes.
    assert result["deposit_method_excluded_count"] == 2
    assert result["deposit_method_excluded_net_cents"] == 0
    assert result["payment_correction_count"] == 0
    assert result["payment_correction_released_cents"] == 0
    assert result["counts"][0] == {
        "denomination_cents": 10_000,
        "quantity": 1,
        "subtotal_cents": 10_000,
    }
    assert len(result["warnings"]) == 1


def test_shortage_is_a_negative_variance(store: Store) -> None:
    _seed_day(store)
    result = cash_drawer.reconcile_cash_drawer(
        store, day=DAY, tz=CAIRO, opening_cents=5_000, counts={10_000: 1, 5_000: 1}
    )
    assert result["counted_cents"] == 15_000
    assert result["variance_cents"] == -2_600
    assert result["balanced"] is False


def test_empty_day_is_zero_not_an_error(store: Store) -> None:
    result = cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={})
    assert result["expected_cents"] == 0
    assert result["movement_count"] == 0
    assert result["balanced"] is True
    assert any("no denominations" in warning for warning in result["warnings"])


def test_count_specs_merge_and_seventy_five_is_7500_cents() -> None:
    assert cash_drawer.parse_count_specs(["75x1", "0.25x4", "75=1"]) == {7500: 2, 25: 4}
    for bad in ("75", "75x", "x2", "0x1", "-5x1", "5x-1"):
        with pytest.raises(ValidationError):
            cash_drawer.parse_count_specs([bad])


def test_bad_inputs_refuse_typed(store: Store) -> None:
    with raises_code(ValidationError, "bad_timezone"):
        cash_drawer.reconcile_cash_drawer(store, day=DAY, tz="Nowhere/Special")
    with pytest.raises(ValidationError):
        cash_drawer.reconcile_cash_drawer(store, day="2026-02-30", tz=CAIRO)
    with pytest.raises(ValidationError):
        cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, opening_cents=-1)
    with pytest.raises(ValidationError):
        cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={100: -1})


def test_unreadable_movement_is_a_read_failure_not_none(store: Store) -> None:
    customer = insert_customer(store, "CUST-1")
    # A fractional-cent amount the integer column could not hold exactly.
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, "
        "note, created_at) VALUES (?, NULL, 'payment', 10.5, 'cash', '', ?)",
        (customer, "2026-01-05T08:00:00Z"),
    )
    with raises_code(EnvironmentError_, "cash_drawer_read_failed", exit_status=2) as caught:
        cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={})
    assert "not the same as no movements" in caught.value.message


def test_missing_payments_table_is_a_read_failure_not_none(store: Store) -> None:
    store.connection.execute("ALTER TABLE payments RENAME TO payments_gone")
    with raises_code(EnvironmentError_, "cash_drawer_read_failed"):
        cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={})


def test_correction_releasing_applied_deposit_is_not_cash_out(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    customer = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store,
        1,
        customer,
        [asset],
        checked_out_at="2026-01-02T08:00:00Z",
        due_at="2026-01-04T08:00:00Z",
        deposit_held_cents=10_000,
    )
    # 60.00 of held deposit kept against the balance (the internal pair),
    # 20.00 paid in cash, then an 80.00 correction with no method
    # named: 60.00 of it only makes the deposit refundable again and
    # crosses no counter, so just the other 20.00 is cash out and the
    # drawer still balances. (A correction paid by a real method
    # hands that money back instead and releases nothing; see the
    # cash-correction test below. This test used to name cash here,
    # which read as 80.00 handed back while also freeing the 60.00
    # for a second refund.)
    _movement(
        store,
        customer,
        "payment",
        6_000,
        "2026-01-05T08:00:00Z",
        method="deposit",
        note="deposit applied to balance",
        rental_id=1,
    )
    _movement(
        store,
        customer,
        "refund",
        6_000,
        "2026-01-05T08:00:00Z",
        method="deposit",
        note="deposit refund: applied to balance",
        rental_id=1,
    )
    _movement(store, customer, "payment", 2_000, "2026-01-05T09:00:00Z", method="cash", rental_id=1)
    _movement(
        store,
        customer,
        "refund",
        8_000,
        "2026-01-05T10:00:00Z",
        note="payment correction",
        rental_id=1,
    )

    result = cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={})
    assert result["payments_in_cents"] == 2_000
    assert result["refunds_out_cents"] == 2_000
    assert result["cash_out_cents"] == 2_000
    assert result["expected_cents"] == 0
    assert result["balanced"] is True
    assert result["payment_correction_count"] == 1
    assert result["payment_correction_released_cents"] == 6_000
    assert result["deposit_method_excluded_count"] == 2
    assert result["deposit_method_excluded_net_cents"] == 0
    assert any("60.00" in warning and "not" in warning for warning in result["warnings"])


def test_cash_correction_of_applied_deposit_is_cash_out(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    customer = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store,
        1,
        customer,
        [asset],
        checked_out_at="2026-01-02T08:00:00Z",
        due_at="2026-01-04T08:00:00Z",
        deposit_held_cents=10_000,
    )
    # Same figures as above, but the 80.00 correction is paid in
    # cash: 80.00 crosses the counter, nothing is released back to
    # custody, and the drawer expects 20.00 in less 80.00 out.
    _movement(
        store,
        customer,
        "payment",
        6_000,
        "2026-01-05T08:00:00Z",
        method="deposit",
        note="deposit applied to balance",
        rental_id=1,
    )
    _movement(
        store,
        customer,
        "refund",
        6_000,
        "2026-01-05T08:00:00Z",
        method="deposit",
        note="deposit refund: applied to balance",
        rental_id=1,
    )
    _movement(store, customer, "payment", 2_000, "2026-01-05T09:00:00Z", method="cash", rental_id=1)
    _movement(
        store,
        customer,
        "refund",
        8_000,
        "2026-01-05T10:00:00Z",
        method="cash",
        note="payment correction",
        rental_id=1,
    )

    result = cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={})
    assert result["payments_in_cents"] == 2_000
    assert result["refunds_out_cents"] == 8_000
    assert result["cash_out_cents"] == 8_000
    assert result["expected_cents"] == -6_000
    assert result["payment_correction_count"] == 1
    assert result["payment_correction_released_cents"] == 0


def test_deposit_method_rows_of_every_kind_are_totalled(store: Store) -> None:
    customer = insert_customer(store, "CUST-1")
    _movement(store, customer, "payment", 1_500, "2026-01-05T08:00:00Z", method="deposit")
    _movement(
        store,
        customer,
        "refund",
        1_500,
        "2026-01-05T08:00:00Z",
        method="deposit",
        note="deposit refund: applied to balance",
    )
    _movement(store, customer, "deposit", 700, "2026-01-05T09:00:00Z", method="deposit")
    _movement(
        store,
        customer,
        "refund",
        300,
        "2026-01-05T10:00:00Z",
        method="deposit",
        note="something else",
    )

    result = cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={})
    assert result["expected_cents"] == 0
    assert result["movement_count"] == 0
    assert result["deposit_applied_internal_cents"] == 1_500
    assert result["deposit_method_excluded_count"] == 4
    assert result["deposit_method_excluded_net_cents"] == 400


@pytest.mark.parametrize("stamp", ["garbage", "2026-01-05T99:00:00Z", "2026-01-05T08:00:00"])
def test_unreadable_created_at_is_a_read_failure_not_none(store: Store, stamp: str) -> None:
    customer = insert_customer(store, "CUST-1")
    _movement(store, customer, "payment", 100, "2026-01-05T08:00:00Z", method="cash")
    # A stamp that cannot be read cannot be proved to be another day's.
    _movement(store, customer, "payment", 200, stamp, method="cash")
    with raises_code(EnvironmentError_, "cash_drawer_read_failed", exit_status=2) as caught:
        cash_drawer.reconcile_cash_drawer(store, day=DAY, tz=CAIRO, counts={})
    assert "created_at" in caught.value.message


def test_spring_forward_day_is_twenty_three_hours(store: Store) -> None:
    customer = insert_customer(store, "CUST-1")
    # America/New_York springs forward on 2026-03-08: the local day
    # runs 05:00Z to 04:00Z next day, 23 hours.
    _movement(
        store, customer, "payment", 400, "2026-03-08T04:30:00Z", method="cash"
    )  # 23:30 EST on 2026-03-07: out
    _movement(
        store, customer, "payment", 100, "2026-03-08T05:30:00Z", method="cash"
    )  # 00:30 EST: in
    _movement(
        store, customer, "payment", 200, "2026-03-09T03:30:00Z", method="cash"
    )  # 23:30 EDT: in
    _movement(
        store, customer, "payment", 800, "2026-03-09T04:30:00Z", method="cash"
    )  # 00:30 EDT on 2026-03-09: out

    result = cash_drawer.reconcile_cash_drawer(
        store, day="2026-03-08", tz="America/New_York", counts={100: 3}
    )
    assert result["window_start_utc"] == "2026-03-08T05:00:00Z"
    assert result["window_end_utc"] == "2026-03-09T04:00:00Z"
    assert result["payments_in_cents"] == 300
    assert result["expected_cents"] == 300
    assert result["balanced"] is True


def test_cli_reconcile_balanced_and_short(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "cli.db")
    cli_ok(db, capsys, "init")
    code, document = run_cli_json(
        db,
        capsys,
        "cash-drawer",
        "reconcile",
        "--date",
        DAY,
        "--timezone",
        CAIRO,
        "--opening",
        "75",
        "--count",
        "50x1",
        "--count",
        "20x1",
        "--count",
        "5x1",
    )
    assert code == 0
    assert document["expected_cents"] == 7_500
    assert document["counted_cents"] == 7_500
    assert document["balanced"] is True

    code, document = run_cli_json(
        db,
        capsys,
        "cash-drawer",
        "reconcile",
        "--date",
        DAY,
        "--timezone",
        CAIRO,
        "--opening",
        "75",
        "--count",
        "50x1",
    )
    assert code == 1
    assert document["variance_cents"] == -2_500

    # Text output shows 75 as 75.00, never a bare 7500 or 75.
    code = run_cli(
        db,
        "cash-drawer",
        "reconcile",
        "--date",
        DAY,
        "--timezone",
        CAIRO,
        "--opening",
        "75",
        "--count",
        "75x1",
    )
    assert code == 0
    assert "expected_cents: 75.00" in capsys.readouterr().out
