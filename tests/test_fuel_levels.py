"""Fuel/charge level out and in, refill charge and waiver."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    balance_cents,
    cli_ok,
    ensure_depot_category,
    hire_cli,
    insert_asset,
    insert_customer,
    insert_reservation,
    raises_code,
    run_cli,
    seed_cli,
)
from kitward import fuel_levels, rentals
from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


def checked_out(store: Store, actor: str) -> int:
    depot_id, category_id = ensure_depot_category(store)
    asset_id = insert_asset(
        store,
        "GEN-1",
        depot_id,
        category_id,
        daily_rate_cents=10_000,
        deposit_cents=0,
        replacement_cents=0,
    )
    customer_id = insert_customer(store, "CUST-1")
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10_000)],
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
        quoted_cents=20_000,
    )
    rental = rentals.checkout(store, actor, reservation_id, START)
    return int(rental["id"])


def test_missing_points_charge_exact_cents(store: Store, actor: str) -> None:
    rental_id = checked_out(store, actor)
    out = fuel_levels.record_fuel_out(store, actor, rental_id, "GEN-1", 80, 75)
    assert out["checkout_level_percent"] == 80
    assert out["charge_cents"] is None
    before = balance_cents(store)
    back = fuel_levels.record_fuel_in(store, actor, rental_id, "GEN-1", 40)
    # 40 missing points at 0.75 a point is exactly 30.00.
    assert back["missing_percent"] == 40
    assert back["charge_cents"] == 3_000
    assert back["charge_id"] is not None
    assert balance_cents(store) == before + 3_000
    charges = store.fetch_all(
        "SELECT kind, amount_cents, note FROM charges WHERE id = ?", (back["charge_id"],)
    )
    assert charges[0]["kind"] == "other"
    assert "fuel refill GEN-1: 40% at 0.75 per percent (80% -> 40%)" in charges[0]["note"]


def test_returning_fuller_charges_nothing(store: Store, actor: str) -> None:
    rental_id = checked_out(store, actor)
    fuel_levels.record_fuel_out(store, actor, rental_id, "GEN-1", 50, 75)
    before = balance_cents(store)
    back = fuel_levels.record_fuel_in(store, actor, rental_id, "GEN-1", 90)
    assert back["missing_percent"] == 0
    assert back["charge_cents"] == 0
    assert back["charge_id"] is None
    assert balance_cents(store) == before


def test_waive_at_return_records_reason_and_no_charge(store: Store, actor: str) -> None:
    rental_id = checked_out(store, actor)
    fuel_levels.record_fuel_out(store, actor, rental_id, "GEN-1", 100, 75)
    before = balance_cents(store)
    back = fuel_levels.record_fuel_in(
        store, actor, rental_id, "GEN-1", 0, waive_reason="gauge was faulty"
    )
    assert back["charge_cents"] == 7_500
    assert back["charge_id"] is None
    assert back["waived_reason"] == "gauge was faulty"
    assert balance_cents(store) == before


def test_waive_after_charge_posts_reversal_once(store: Store, actor: str) -> None:
    rental_id = checked_out(store, actor)
    fuel_levels.record_fuel_out(store, actor, rental_id, "GEN-1", 100, 75)
    before = balance_cents(store)
    fuel_levels.record_fuel_in(store, actor, rental_id, "GEN-1", 0)
    assert balance_cents(store) == before + 7_500
    with raises_code(ValidationError, "reason_required"):
        fuel_levels.waive_fuel_charge(store, actor, rental_id, "GEN-1", "  ")
    waived = fuel_levels.waive_fuel_charge(
        store, actor, rental_id, "GEN-1", "customer refuelled, receipt shown"
    )
    assert waived["reversal_charge_cents"] == -7_500
    assert balance_cents(store) == before
    with raises_code(ConflictError, "fuel_charge_waived"):
        fuel_levels.waive_fuel_charge(store, actor, rental_id, "GEN-1", "again")


def test_refusals_are_typed_not_empty(store: Store, actor: str) -> None:
    rental_id = checked_out(store, actor)
    with raises_code(NotFoundError, "fuel_level_missing"):
        fuel_levels.record_fuel_in(store, actor, rental_id, "GEN-1", 10)
    with raises_code(NotFoundError, "asset_not_on_rental"):
        fuel_levels.record_fuel_out(store, actor, rental_id, "NOPE-1", 10, 75)
    with raises_code(ValidationError, "bad_int"):
        fuel_levels.record_fuel_out(store, actor, rental_id, "GEN-1", 101, 75)
    fuel_levels.record_fuel_out(store, actor, rental_id, "GEN-1", 80, 75)
    with raises_code(ConflictError, "fuel_level_exists"):
        fuel_levels.record_fuel_out(store, actor, rental_id, "GEN-1", 80, 75)
    fuel_levels.record_fuel_in(store, actor, rental_id, "GEN-1", 80)
    with raises_code(ConflictError, "fuel_level_returned"):
        fuel_levels.record_fuel_in(store, actor, rental_id, "GEN-1", 80)
    with raises_code(NotFoundError, "not_found"):
        fuel_levels.list_fuel_levels(store, 999_999)


def test_unreadable_records_raise_instead_of_reading_empty(store: Store, actor: str) -> None:
    rental_id = checked_out(store, actor)
    store.connection.execute("DROP TABLE rental_fuel_levels")
    with raises_code(EnvironmentError_, "fuel_level_read_failed"):
        fuel_levels.list_fuel_levels(store, rental_id)


def test_cli_fuel_out_and_in(tmp_path: object, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "fuel.db")  # type: ignore[operator]
    seed_cli(db, capsys)
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-01-05T09:00:00+00:00",
        "2026-01-07T09:00:00+00:00",
        "DRILL-1",
        deposit="0",
    )
    out = cli_ok(
        db,
        capsys,
        "rental",
        "fuel-out",
        str(rental_id),
        "--asset",
        "DRILL-1",
        "--level-percent",
        "100",
        "--refill-price-per-percent",
        "0.75",
    )
    assert out["checkout_level_percent"] == 100
    back = cli_ok(
        db,
        capsys,
        "rental",
        "fuel-in",
        str(rental_id),
        "--asset",
        "DRILL-1",
        "--level-percent",
        "0",
    )
    # 100 points at 0.75 is exactly 7500 cents; the text rendering
    # shows it as 75.00, never bare 75.
    assert back["charge_cents"] == 7_500
    assert run_cli(db, "rental", "fuel-list", str(rental_id)) == 0
    assert "75.00" in capsys.readouterr().out
    listed = cli_ok(db, capsys, "rental", "fuel-list", str(rental_id))
    assert listed[0]["asset_code"] == "DRILL-1"
    assert listed[0]["missing_percent"] == 100
