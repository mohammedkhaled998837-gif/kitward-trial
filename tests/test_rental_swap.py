"""Mid-rental asset swap: money, deposit custody, breakdown, refusals.

Seed fleet: GEN-1 100.00/day deposit 500.00, GEN-2 150.00/day deposit
750.00, same category. Rentals below run two days from START.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    START,
    at,
    audit_actions,
    charges_for,
    hire_cli,
    insert_asset,
    insert_category,
    run_cli,
    seed_cli,
    seed_fleet,
)
from kitward import (
    accessories,
    bookings,
    fuel_levels,
    ledger,
    partial_returns,
    pricing,
    rental_swap,
    rentals,
)
from kitward.errors import ConflictError, EnvironmentError_, StateError, ValidationError
from kitward.store import Store

ACTOR = "tester"


def checked_out(store: Store, asset: str = "GEN-1", deposit: int = 50000) -> int:
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", START, at(days=2), asset_codes=[asset]
    )
    bookings.confirm_reservation(store, ACTOR, int(reservation["id"]))
    rental = rentals.checkout(
        store, ACTOR, int(reservation["id"]), START, deposit_held_cents=deposit
    )
    return int(rental["id"])


@pytest.fixture()
def rental_id(store: Store) -> int:
    seed_fleet(store)
    return checked_out(store)


def test_swap_to_dearer_asset_charges_remaining_days_and_tops_up_deposit(
    store: Store, rental_id: int
) -> None:
    result = rental_swap.swap_asset(
        store,
        ACTOR,
        rental_id,
        "GEN-1",
        "GEN-2",
        at(days=1),
        deposit_delta_cents=25000,
        note="generator failed on site",
        charge_dearer=True,
    )
    swap = result["swap"]
    assert result["status"] == "out"
    assert swap["remaining_days"] == 1
    assert swap["rate_adjustment_cents"] == 5000
    assert swap["deposit_required_delta_cents"] == 25000
    assert swap["deposit_held_cents"] == 75000
    assert swap["broken_asset_status"] == "maintenance"
    assert [(c["kind"], c["amount_cents"]) for c in charges_for(store, rental_id)] == [
        ("rental", 20000),
        ("rental", 5000),
    ]
    assert ledger.customer_balance_cents(store, "CUST-1") == 25000
    statement = ledger.rental_statement(store, rental_id)
    assert [line["asset_code"] for line in statement["lines"]] == ["GEN-2"]
    assert statement["lines"][0]["daily_rate_cents"] == 15000
    assert statement["deposit_remaining_cents"] == 75000
    broken = store.fetch_one("SELECT status FROM assets WHERE code = 'GEN-1'")
    assert broken is not None and broken["status"] == "maintenance"
    order = store.fetch_one(
        "SELECT kind, status FROM maintenance_orders WHERE id = ?",
        (swap["maintenance_order_id"],),
    )
    assert order == {"kind": "breakdown", "status": "in_progress"}
    record = store.fetch_one("SELECT * FROM rental_swaps WHERE rental_id = ?", (rental_id,))
    assert record is not None
    assert record["rate_adjustment_cents"] == 5000
    assert record["deposit_delta_cents"] == 25000
    assert audit_actions(store, "rental", rental_id)[-1] == "rental.swap"


def test_swap_to_cheaper_asset_credits_and_releases_deposit(store: Store) -> None:
    seed_fleet(store)
    rental_id = checked_out(store, "GEN-2", deposit=75000)
    result = rental_swap.swap_asset(
        store, ACTOR, rental_id, "GEN-2", "GEN-1", at(days=1), deposit_delta_cents=-25000
    )
    swap = result["swap"]
    assert swap["rate_adjustment_cents"] == -5000
    assert swap["deposit_required_delta_cents"] == -25000
    assert ledger.customer_balance_cents(store, "CUST-1") == 25000
    statement = ledger.rental_statement(store, rental_id)
    assert statement["deposit_remaining_cents"] == 50000


def test_swap_without_deposit_delta_moves_no_custody(store: Store, rental_id: int) -> None:
    result = rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    assert result["swap"]["deposit_required_delta_cents"] == 25000
    assert result["swap"]["deposit_delta_cents"] == 0
    assert result["swap"]["deposit_payment"] is None
    assert ledger.rental_statement(store, rental_id)["deposit_remaining_cents"] == 50000


def test_swap_refuses_booked_replacement_and_writes_nothing(store: Store, rental_id: int) -> None:
    other = bookings.create_reservation(
        store, ACTOR, "CUST-2", at(days=1), at(days=3), asset_codes=["GEN-2"]
    )
    bookings.confirm_reservation(store, ACTOR, int(other["id"]))
    charges_before = charges_for(store, rental_id)
    with pytest.raises(ConflictError) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    assert caught.value.code == "booking_conflict"
    assert charges_for(store, rental_id) == charges_before
    assert store.fetch_all("SELECT id FROM rental_swaps") == []
    broken = store.fetch_one("SELECT status FROM assets WHERE code = 'GEN-1'")
    assert broken is not None and broken["status"] == "available"


def test_swap_refusals(store: Store, rental_id: int) -> None:
    with pytest.raises(StateError) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "DRILL-1", "GEN-2", at(days=1))
    assert caught.value.code == "asset_not_on_rental"
    with pytest.raises(ValidationError) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-1", at(days=1))
    assert caught.value.code == "same_asset"
    with pytest.raises(ValidationError) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=2))
    assert caught.value.code == "swap_after_due"
    with pytest.raises(ConflictError) as caught:
        rental_swap.swap_asset(
            store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1), deposit_delta_cents=-50001
        )
    assert caught.value.code == "deposit_exceeded"
    other_category = insert_category(store, "LIFT")
    insert_asset(store, "LIFT-1", 1, other_category)
    with pytest.raises(ValidationError) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "LIFT-1", at(days=1))
    assert caught.value.code == "category_mismatch"
    rentals.return_rental(store, ACTOR, rental_id, at(days=2))
    with pytest.raises(StateError) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    assert caught.value.code == "not_out"


def test_swap_unreadable_rate_is_a_read_error_not_empty(store: Store, rental_id: int) -> None:
    store.connection.execute("UPDATE assets SET daily_rate_cents = 'broken' WHERE code = 'GEN-2'")
    with pytest.raises(EnvironmentError_) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    assert caught.value.code == "swap_read_failed"
    assert store.fetch_all("SELECT id FROM rental_swaps") == []


def test_cli_swap_renders_adjustment_as_money(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(
        db,
        capsys,
        assets=(
            ("GEN-1", "Generator", "100.00", "500.00", "9000.00"),
            ("GEN-2", "Bigger generator", "175.00", "500.00", "9000.00"),
        ),
    )
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-01-05T09:00:00Z",
        "2026-01-07T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    code = run_cli(
        db,
        "rental",
        "swap",
        str(rental_id),
        "--from",
        "GEN-1",
        "--to",
        "GEN-2",
        "--at",
        "2026-01-06T09:00:00Z",
        "--charge-dearer",
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "75.00" in out


def test_swap_to_dearer_asset_default_keeps_agreed_price(store: Store, rental_id: int) -> None:
    result = rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    swap = result["swap"]
    assert swap["rate_adjustment_cents"] == 0
    assert swap["dearer_not_charged"] is True
    assert swap["charge"] is None
    assert [(c["kind"], c["amount_cents"]) for c in charges_for(store, rental_id)] == [
        ("rental", 20000)
    ]
    statement = ledger.rental_statement(store, rental_id)
    assert statement["lines"][0]["asset_code"] == "GEN-2"
    assert statement["lines"][0]["daily_rate_cents"] == 10000


def test_swap_cheaper_with_customer_discount_credits_ninety(store: Store) -> None:
    # Shaaban's example: 10% customer discount, 100.00/day swapped to
    # 80.00/day, five days remaining -- credit 90.00, not 100.00.
    seed_fleet(store)
    insert_asset(store, "GEN-3", 1, 1, daily_rate_cents=8000, deposit_cents=50000)
    reservation = bookings.create_reservation(
        store,
        ACTOR,
        "CUST-1",
        START,
        at(days=6),
        asset_codes=["GEN-1"],
        pricing_rule=pricing.PricingRule(customer_discount_percent=10),
    )
    assert reservation["quoted_cents"] == 54000
    bookings.confirm_reservation(store, ACTOR, int(reservation["id"]))
    rental = rentals.checkout(store, ACTOR, int(reservation["id"]), START, deposit_held_cents=50000)
    result = rental_swap.swap_asset(store, ACTOR, int(rental["id"]), "GEN-1", "GEN-3", at(days=1))
    swap = result["swap"]
    assert swap["remaining_days"] == 5
    assert swap["priced_old_remaining_cents"] == 45000
    assert swap["priced_new_remaining_cents"] == 36000
    assert swap["rate_adjustment_cents"] == -9000


def test_fuel_out_on_broken_asset_can_be_closed_after_swap(store: Store, rental_id: int) -> None:
    # GEN-1 leaves at 80%, breaks, GEN-2 replaces it. The old asset's
    # returning level (40%) must still record: 40 points x 75 = 3000.
    fuel_levels.record_fuel_out(store, ACTOR, rental_id, "GEN-1", 80, 75)
    rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    back = fuel_levels.record_fuel_in(store, ACTOR, rental_id, "GEN-1", 40)
    assert back["missing_percent"] == 40
    assert back["charge_cents"] == 3000
    assert ("other", 3000) in [
        (c["kind"], c["amount_cents"]) for c in charges_for(store, rental_id)
    ]
    waived = fuel_levels.waive_fuel_charge(store, ACTOR, rental_id, "GEN-1", "broke down on site")
    assert waived["reversal_charge_cents"] == -3000


def test_partial_return_of_replacement_after_swap_closes_rental(
    store: Store, rental_id: int
) -> None:
    rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    result = partial_returns.partial_return(store, ACTOR, rental_id, ["GEN-2"], at(days=2))
    assert result["status"] == "returned"
    assert result["remaining_assets"] == []
    assert result["deposit_releasable_total_cents"] == 50000


def test_swap_refuses_asset_already_partially_returned(store: Store) -> None:
    seed_fleet(store)
    gen1 = store.fetch_one("SELECT depot_id, category_id FROM assets WHERE code = 'GEN-1'")
    assert gen1 is not None
    insert_asset(store, "GEN-3", int(gen1["depot_id"]), int(gen1["category_id"]))
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", START, at(days=2), asset_codes=["GEN-1", "GEN-3"]
    )
    bookings.confirm_reservation(store, ACTOR, int(reservation["id"]))
    rental = rentals.checkout(
        store, ACTOR, int(reservation["id"]), START, deposit_held_cents=100000
    )
    rental_id = int(rental["id"])
    partial_returns.partial_return(store, ACTOR, rental_id, ["GEN-1"], at(days=1))
    with pytest.raises(StateError) as caught:
        rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    assert caught.value.code == "already_returned"
    # The line still out can still be partially returned afterwards.
    result = partial_returns.partial_return(store, ACTOR, rental_id, ["GEN-3"], at(days=2))
    assert result["status"] == "returned"
    assert result["deposit_releasable_total_cents"] == 100000


def test_accessories_issued_on_broken_asset_stay_returnable_after_swap(
    store: Store, rental_id: int
) -> None:
    accessories.define_accessory(
        store,
        ACTOR,
        name="ignition key",
        asset_code="GEN-1",
        quantity=2,
        missing_charge_cents=7500,
    )
    accessories.issue_accessory(store, ACTOR, rental_id, "GEN-1", "ignition key", 2)
    rental_swap.swap_asset(store, ACTOR, rental_id, "GEN-1", "GEN-2", at(days=1))
    status = accessories.accessory_status(store, rental_id)
    old = next(i for i in status["items"] if i["asset_code"] == "GEN-1")
    assert old["outstanding"] == 2
    assert old["potential_charge_cents"] == 15000
    status = accessories.return_accessory(store, ACTOR, rental_id, "GEN-1", "ignition key", 2)
    old = next(i for i in status["items"] if i["asset_code"] == "GEN-1")
    assert old["outstanding"] == 0
