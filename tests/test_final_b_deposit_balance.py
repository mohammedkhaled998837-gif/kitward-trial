"""Final batch B: one deposit balance, exact figures from the shop."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import START, at, confirm_ok
from kitward import (
    booking_lifecycle,
    bookings,
    customers,
    deposit_instalments,
    ledger,
    partial_returns,
    registry,
    rental_swap,
    rentals,
)
from kitward.errors import ConflictError
from kitward.store import Store


def seed_assets(store: Store, actor: str, deposits: dict[str, int]) -> None:
    registry.add_depot(store, actor, "NORTH", "North depot")
    registry.add_category(store, actor, "POWER", "Power tools")
    customers.add_customer(store, actor, "CUST-1", "Alpha Builders")
    for code, deposit in deposits.items():
        registry.add_asset(store, actor, code, code, "POWER", "NORTH", 1_000, deposit, 0)


def checkout_assets(
    store: Store, actor: str, codes: list[str], held_cents: int
) -> tuple[int, int]:
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=codes
    )
    confirm_ok(store, actor, int(draft["id"]))
    rental = rentals.checkout(
        store, actor, int(draft["id"]), START, deposit_held_cents=held_cents
    )
    return int(draft["id"]), int(rental["id"])


def test_plan_paid_in_full_checkout_counter_due_is_zero(store: Store, actor: str) -> None:
    # Plan 100.00 paid in full: counter suggestion is 0, held stays 100.00,
    # and taking another 100.00 at the counter needs explicit confirmation.
    seed_assets(store, actor, {"A-1": 10_000})
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=["A-1"]
    )
    reservation_id = int(draft["id"])
    confirm_ok(store, actor, reservation_id)
    deposit_instalments.create_plan(
        store, actor, reservation_id, 1, START, total_cents=10_000
    )
    deposit_instalments.record_payment(store, actor, reservation_id, 10_000)
    from kitward.deposit_balance import checkout_deposit_position

    position = checkout_deposit_position(store, reservation_id)
    assert position["agreed_cents"] == 10_000
    assert position["paid_on_account_cents"] == 10_000
    assert position["counter_due_cents"] == 0
    with pytest.raises(ConflictError):
        rentals.checkout(
            store, actor, reservation_id, START, deposit_held_cents=10_000
        )
    rental = rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=0)
    assert rental["deposit_held_cents"] == 10_000


def test_applied_share_of_returned_line_cannot_be_refunded(
    store: Store, actor: str
) -> None:
    # A and B deposit 50.00 each, A returned, 50.00 applied by hand with
    # --method deposit: refundable now is 0, not another 50.00.
    seed_assets(store, actor, {"A-1": 5_000, "B-1": 5_000})
    _reservation_id, rental_id = checkout_assets(store, actor, ["A-1", "B-1"], 10_000)
    partial_returns.partial_return(store, actor, rental_id, ["A-1"], at(days=1))
    ledger.record_payment(
        store, actor, "CUST-1", 5_000, rental_id=rental_id, method="deposit"
    )
    from kitward.deposit_balance import deposit_balance

    balance = deposit_balance(store, rental_id)
    assert balance["releasable_cents"] == 5_000
    assert balance["applied_cents"] == 5_000
    assert balance["refundable_now_cents"] == 0
    with pytest.raises(ConflictError):
        ledger.refund_deposit(store, actor, rental_id, 5_000)


def test_swap_releasable_recomputed_from_current_lines(
    store: Store, actor: str
) -> None:
    # A, B, C deposit 10.00 each (held 30.00); A returned, B swapped for
    # D (deposit 30.00), D returned: refundable is 24.00, not 28.00.
    seed_assets(store, actor, {"A-1": 1_000, "B-1": 1_000, "C-1": 1_000, "D-1": 3_000})
    _reservation_id, rental_id = checkout_assets(
        store, actor, ["A-1", "B-1", "C-1"], 3_000
    )
    partial_returns.partial_return(store, actor, rental_id, ["A-1"], at(days=1))
    rental_swap.swap_asset(store, actor, rental_id, "B-1", "D-1", at(days=1, hours=1))
    partial_returns.partial_return(store, actor, rental_id, ["D-1"], at(days=1, hours=2))
    from kitward.deposit_balance import deposit_balance

    balance = deposit_balance(store, rental_id)
    assert balance["held_cents"] == 3_000
    assert balance["releasable_cents"] == 2_400
    assert balance["refundable_now_cents"] == 2_400
    with pytest.raises(ConflictError):
        ledger.refund_deposit(store, actor, rental_id, 2_800)
    refund = ledger.refund_deposit(store, actor, rental_id, 2_400)
    assert refund["deposit_remaining_cents"] == 600


def test_cancelled_plan_no_arrears_and_settle_capped_at_paid(
    store: Store, actor: str
) -> None:
    # Plan 100.00, 40.00 paid, reservation cancelled: no arrears of
    # 60.00, and a recorded settle command returns at most the 40.00.
    seed_assets(store, actor, {"A-1": 10_000})
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=["A-1"]
    )
    reservation_id = int(draft["id"])
    confirm_ok(store, actor, reservation_id)
    deposit_instalments.create_plan(
        store, actor, reservation_id, 1, START - timedelta(days=1), total_cents=10_000
    )
    deposit_instalments.record_payment(store, actor, reservation_id, 4_000)
    booking_lifecycle.cancel_reservation(store, actor, reservation_id)
    status = deposit_instalments.plan_status(store, reservation_id, as_of=START)
    assert status["arrears_cents"] == 0
    assert status["paid_on_account_cents"] == 4_000
    assert status["refundable_on_account_cents"] == 4_000
    with pytest.raises(ConflictError):
        deposit_instalments.settle_cancelled_plan(
            store, actor, reservation_id, 4_001
        )
    settled = deposit_instalments.settle_cancelled_plan(
        store, actor, reservation_id, 4_000, method="cash"
    )
    assert settled["settled_cents"] == 4_000
    assert settled["refundable_on_account_cents"] == 0
    with pytest.raises(ConflictError):
        deposit_instalments.settle_cancelled_plan(store, actor, reservation_id, 1)


def test_credit_limit_400_less_50_over_300_refused(store: Store, actor: str) -> None:
    # Already fixed on release; pinned here with the batch figures.
    registry.add_depot(store, actor, "NORTH", "North depot")
    registry.add_category(store, actor, "POWER", "Power tools")
    customers.add_customer(
        store, actor, "CUST-1", "Alpha Builders", credit_limit_cents=30_000
    )
    registry.add_asset(store, actor, "A-1", "A-1", "POWER", "NORTH", 20_000, 5_000, 0)
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=["A-1"]
    )
    assert draft["quoted_cents"] == 40_000
    confirm_ok(store, actor, int(draft["id"]))
    with pytest.raises(ConflictError) as caught:
        rentals.checkout(
            store, actor, int(draft["id"]), START, deposit_held_cents=5_000
        )
    assert caught.value.code == "credit_limit"
