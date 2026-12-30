"""Price suggestions measured exactly on seeded utilisation worlds."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    audit_count,
    ensure_depot_category,
    insert_asset,
    insert_category,
    insert_customer,
    insert_reservation,
    raises_code,
)
from kitward import price_history, price_optimization
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


def _hire(
    store: Store,
    customer_id: int,
    asset_id: int,
    rate: int,
    starts_at: str,
    ends_at: str,
    charge_cents: int,
    *,
    status: str = "confirmed",
) -> None:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, rate)],
        starts_at=starts_at,
        ends_at=ends_at,
        status=status,
        quoted_cents=charge_cents,
    )
    if status not in ("confirmed", "fulfilled"):
        return
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, ?, ?, ?, 'returned', ?)",
        (reservation_id, starts_at, ends_at, ends_at, starts_at),
    )
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
        (int(cursor.lastrowid or 0), "rental", charge_cents, starts_at),
    )


def _by_code(report: dict) -> dict:  # type: ignore[type-arg]
    return {entry["asset_code"]: entry for entry in report["assets"]}


@pytest.fixture()
def directional_world(store: Store) -> Store:
    """Ninety days to 1 April: 90/50/10/0 percent utilisation."""
    depot_id, category_id = ensure_depot_category(store, "NORTH", "POWER")
    customer_id = insert_customer(store, "CUST-1")
    hot = insert_asset(store, "HOT-1", depot_id, category_id, daily_rate_cents=10000)
    mid = insert_asset(store, "MID-1", depot_id, category_id, daily_rate_cents=20000)
    cold = insert_asset(store, "COLD-1", depot_id, category_id, daily_rate_cents=10000)
    idle = insert_asset(store, "IDLE-1", depot_id, category_id, daily_rate_cents=5000)
    insert_asset(store, "RET-1", depot_id, category_id, status="retired")
    with store.transaction():
        _hire(
            store, customer_id, hot, 10000, "2026-01-01T00:00:00Z", "2026-03-23T00:00:00Z", 810000
        )
        _hire(
            store, customer_id, mid, 20000, "2026-01-01T00:00:00Z", "2026-02-15T00:00:00Z", 900000
        )
        _hire(
            store, customer_id, cold, 10000, "2026-01-01T00:00:00Z", "2026-01-10T00:00:00Z", 90000
        )
        # A draft holds nothing and must not rescue the idle asset.
        _hire(
            store,
            customer_id,
            idle,
            5000,
            "2026-01-01T00:00:00Z",
            "2026-04-01T00:00:00Z",
            450000,
            status="draft",
        )
    return store


def test_directional_suggestions_are_exact(directional_world: Store) -> None:
    before = audit_count(directional_world)
    report = price_optimization.price_optimization_report(
        directional_world, as_of="2026-04-01T00:00:00Z"
    )
    assert audit_count(directional_world) == before
    assert [e["asset_code"] for e in report["assets"]] == ["IDLE-1", "COLD-1", "HOT-1", "MID-1"]
    entries = _by_code(report)
    hot = entries["HOT-1"]
    assert hot["rank"] == 3
    assert hot["utilization_percent"] == 90.0
    assert hot["booked_seconds"] == 81 * 86400
    assert hot["category_median_daily_rate_cents"] == 10000
    assert hot["rate_vs_category_median_percent"] == 0.0
    assert hot["rental_revenue_cents"] == 810000
    assert hot["revenue_per_window_day_cents"] == 9000
    assert hot["revenue_per_booked_day_cents"] == 10000
    assert hot["elasticity"] is None
    assert hot["elasticity_source"] == "none"
    assert hot["action"] == "increase"
    assert hot["suggested_change_percent"] == 10
    assert hot["suggested_daily_rate_cents"] == 11000
    assert hot["projected_gain_daily_cents"] is None
    assert hot["confidence"] == "low"
    assert hot["reasons"] == ["utilization_at_or_above_85_percent"]
    cold = entries["COLD-1"]
    assert cold["utilization_percent"] == 10.0
    assert cold["action"] == "decrease"
    assert cold["suggested_change_percent"] == -15
    assert cold["suggested_daily_rate_cents"] == 8500
    assert cold["reasons"] == ["utilization_below_25_percent"]
    mid = entries["MID-1"]
    assert mid["utilization_percent"] == 50.0
    assert mid["rate_vs_category_median_percent"] == 100.0
    assert mid["action"] == "hold"
    assert mid["suggested_daily_rate_cents"] == 20000
    idle = entries["IDLE-1"]
    assert idle["utilization_percent"] == 0.0
    assert idle["bookings_started"] == 0
    assert idle["suggested_change_percent"] == -20
    assert idle["suggested_daily_rate_cents"] == 4000
    assert idle["revenue_per_booked_day_cents"] is None
    assert idle["reasons"] == ["no_bookings_in_window"]
    totals = report["totals"]
    assert totals["asset_count"] == 4
    assert totals["excluded_not_rentable_count"] == 1
    assert totals["actions"] == {
        "increase": 1,
        "decrease": 2,
        "hold": 1,
        "set_rate": 0,
        "insufficient_data": 0,
    }
    assert totals["booked_seconds"] == 135 * 86400
    assert totals["capacity_seconds"] == 360 * 86400
    assert totals["utilization_percent"] == 37.5
    assert totals["rental_revenue_cents"] == 1800000
    assert totals["modelled_asset_count"] == 0
    assert totals["projected_gain_daily_cents"] == 0
    assert totals["projected_gain_percent"] is None
    assert totals["mean_suggested_change_percent"] == -6.25
    rows = price_optimization.price_optimization_rows(report)
    assert rows[0]["asset_code"] == "IDLE-1"
    assert rows[0]["suggested_daily_rate_cents"] == 4000
    assert rows[0]["projected_gain_daily_cents"] is None


def test_max_change_caps_directional_moves(directional_world: Store) -> None:
    report = price_optimization.price_optimization_report(
        directional_world, as_of="2026-04-01T00:00:00Z", max_change_percent=5, limit=2
    )
    assert report["truncated"] is True
    assert [e["asset_code"] for e in report["assets"]] == ["COLD-1", "HOT-1"]
    entries = _by_code(report)
    assert entries["HOT-1"]["suggested_daily_rate_cents"] == 10500
    assert entries["COLD-1"]["suggested_daily_rate_cents"] == 9500
    # Totals still cover every selected asset.
    assert report["totals"]["asset_count"] == 4
    assert report["totals"]["rental_revenue_cents"] == 1800000


def test_offset_as_of_matches_utc(directional_world: Store) -> None:
    utc = price_optimization.price_optimization_report(
        directional_world, as_of="2026-04-01T00:00:00Z"
    )
    offset = price_optimization.price_optimization_report(
        directional_world, as_of="2026-04-01T02:00:00+02:00"
    )
    assert offset["assets"] == utc["assets"]
    assert offset["totals"] == utc["totals"]


@pytest.fixture()
def elasticity_world(store: Store) -> Store:
    """Rate rises on 1 March; measured elasticities -0.5 and -2."""
    depot_id, power_id = ensure_depot_category(store, "NORTH", "POWER")
    drill_id = insert_category(store, "DRILL")
    customer_id = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", depot_id, power_id, daily_rate_cents=10000)
    saw = insert_asset(store, "SAW-1", depot_id, power_id, daily_rate_cents=10000)
    drill = insert_asset(store, "DRILL-1", depot_id, drill_id, daily_rate_cents=10000)
    with store.transaction():
        _hire(
            store, customer_id, gen, 10000, "2026-02-01T00:00:00Z", "2026-02-15T00:00:00Z", 140000
        )
        _hire(
            store, customer_id, gen, 12500, "2026-03-01T00:00:00Z", "2026-03-13T06:00:00Z", 153125
        )
        _hire(
            store, customer_id, saw, 10000, "2026-03-01T00:00:00Z", "2026-03-15T00:00:00Z", 140000
        )
        _hire(
            store, customer_id, drill, 10000, "2026-02-01T00:00:00Z", "2026-02-15T00:00:00Z", 140000
        )
        _hire(
            store, customer_id, drill, 12500, "2026-03-01T00:00:00Z", "2026-03-08T00:00:00Z", 87500
        )
    price_history.record_rate_change(
        store, "tester", "GEN-1", 12500, "spring demand", at="2026-03-01T00:00:00Z"
    )
    price_history.record_rate_change(
        store, "tester", "DRILL-1", 12500, "spring demand", at="2026-03-01T00:00:00Z"
    )
    return store


def test_modelled_suggestions_are_exact(elasticity_world: Store) -> None:
    report = price_optimization.price_optimization_report(
        elasticity_world,
        window_days=28,
        elasticity_window_days=28,
        as_of="2026-03-29T00:00:00Z",
    )
    assert [e["asset_code"] for e in report["assets"]] == ["DRILL-1", "GEN-1", "SAW-1"]
    entries = _by_code(report)
    gen = entries["GEN-1"]
    assert gen["utilization_percent"] == 43.75
    assert gen["elasticity"] == -0.5
    assert gen["elasticity_source"] == "asset"
    assert gen["elasticity_sample_count"] == 1
    assert gen["category_median_daily_rate_cents"] == 11250
    assert gen["rate_vs_category_median_percent"] == 11.11
    assert gen["rental_revenue_cents"] == 153125
    assert gen["revenue_per_window_day_cents"] == 5469
    assert gen["revenue_per_booked_day_cents"] == 12500
    # One measured change caps the grid at ten percent even though
    # the inelastic model would keep gaining past it.
    assert gen["action"] == "increase"
    assert gen["suggested_change_percent"] == 10
    assert gen["suggested_daily_rate_cents"] == 13750
    assert gen["projected_utilization_percent"] == 41.56
    assert gen["baseline_projected_daily_revenue_cents"] == 5469
    assert gen["projected_daily_revenue_cents"] == 5715
    assert gen["projected_gain_daily_cents"] == 246
    assert gen["projected_gain_percent"] == 4.5
    assert gen["reasons"] == ["elasticity_from_asset_history", "inelastic_demand"]
    saw = entries["SAW-1"]
    assert saw["elasticity"] == -0.5
    assert saw["elasticity_source"] == "category"
    assert saw["suggested_daily_rate_cents"] == 11000
    assert saw["projected_utilization_percent"] == 47.5
    assert saw["projected_gain_daily_cents"] == 225
    assert saw["reasons"] == ["elasticity_from_category_history", "inelastic_demand"]
    drill = entries["DRILL-1"]
    assert drill["utilization_percent"] == 25.0
    assert drill["elasticity"] == -2.0
    assert drill["action"] == "decrease"
    assert drill["suggested_change_percent"] == -10
    assert drill["suggested_daily_rate_cents"] == 11250
    assert drill["projected_utilization_percent"] == 30.0
    assert drill["baseline_projected_daily_revenue_cents"] == 3125
    assert drill["projected_daily_revenue_cents"] == 3375
    assert drill["projected_gain_daily_cents"] == 250
    assert drill["projected_gain_percent"] == 8.0
    assert drill["reasons"] == ["elasticity_from_asset_history", "elastic_demand"]
    totals = report["totals"]
    assert totals["modelled_asset_count"] == 3
    assert totals["baseline_projected_daily_revenue_cents"] == 13594
    assert totals["suggested_projected_daily_revenue_cents"] == 14315
    assert totals["projected_gain_daily_cents"] == 721
    assert totals["projected_gain_percent"] == 5.3
    assert totals["mean_suggested_change_percent"] == 3.33
    assert totals["actions"]["increase"] == 2
    assert totals["actions"]["decrease"] == 1


def test_zero_rate_and_short_window(store: Store) -> None:
    depot_id, category_id = ensure_depot_category(store, "NORTH", "POWER")
    customer_id = insert_customer(store, "CUST-1")
    insert_asset(store, "FREE-1", depot_id, category_id, daily_rate_cents=0)
    peer = insert_asset(store, "PEER-1", depot_id, category_id, daily_rate_cents=10000)
    new = insert_asset(store, "NEW-1", depot_id, category_id, daily_rate_cents=10000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-03-26T00:00:00Z' WHERE id = ?", (new,)
    )
    with store.transaction():
        _hire(
            store, customer_id, peer, 10000, "2026-01-01T00:00:00Z", "2026-02-15T00:00:00Z", 450000
        )
    report = price_optimization.price_optimization_report(store, as_of="2026-04-01T00:00:00Z")
    entries = _by_code(report)
    free = entries["FREE-1"]
    assert free["action"] == "set_rate"
    assert free["suggested_change_percent"] is None
    assert free["suggested_daily_rate_cents"] == 10000
    assert free["reasons"] == ["zero_daily_rate", "category_median_rate"]
    fresh = entries["NEW-1"]
    assert fresh["effective_window_seconds"] == 6 * 86400
    assert fresh["action"] == "insufficient_data"
    assert fresh["confidence"] == "none"
    assert fresh["suggested_daily_rate_cents"] == 10000
    assert fresh["reasons"] == ["effective_window_under_7_days"]
    assert entries["PEER-1"]["action"] == "hold"


def test_perverse_and_zero_demand_elasticity(store: Store) -> None:
    depot_id, power_id = ensure_depot_category(store, "NORTH", "POWER")
    drill_id = insert_category(store, "DRILL")
    customer_id = insert_customer(store, "CUST-1")
    odd = insert_asset(store, "ODD-1", depot_id, power_id, daily_rate_cents=10000)
    gone = insert_asset(store, "GONE-1", depot_id, drill_id, daily_rate_cents=10000)
    with store.transaction():
        _hire(store, customer_id, odd, 10000, "2026-02-01T00:00:00Z", "2026-02-08T00:00:00Z", 70000)
        _hire(
            store, customer_id, odd, 12500, "2026-03-01T00:00:00Z", "2026-03-15T00:00:00Z", 175000
        )
        _hire(
            store, customer_id, gone, 10000, "2026-02-01T00:00:00Z", "2026-02-15T00:00:00Z", 140000
        )
        _hire(
            store, customer_id, gone, 12500, "2026-03-01T00:00:00Z", "2026-03-08T00:00:00Z", 87500
        )
    price_history.record_rate_change(
        store, "tester", "ODD-1", 12500, "test", at="2026-03-01T00:00:00Z"
    )
    price_history.record_rate_change(
        store, "tester", "GONE-1", 12500, "test", at="2026-03-01T00:00:00Z"
    )
    march = price_optimization.price_optimization_report(
        store, window_days=28, elasticity_window_days=28, as_of="2026-03-29T00:00:00Z"
    )
    odd_entry = _by_code(march)["ODD-1"]
    assert odd_entry["elasticity"] == 4.0
    assert odd_entry["action"] == "hold"
    assert odd_entry["projected_gain_daily_cents"] is None
    assert odd_entry["reasons"] == ["perverse_elasticity_ignored", "utilization_in_hold_band"]
    april = price_optimization.price_optimization_report(
        store, window_days=28, elasticity_window_days=28, as_of="2026-04-26T00:00:00Z"
    )
    gone_entry = _by_code(april)["GONE-1"]
    assert gone_entry["utilization_percent"] == 0.0
    assert gone_entry["elasticity"] == -2.0
    assert gone_entry["action"] == "decrease"
    assert gone_entry["suggested_change_percent"] == -20
    assert gone_entry["suggested_daily_rate_cents"] == 10000
    assert gone_entry["reasons"] == [
        "elasticity_cannot_price_zero_demand",
        "no_bookings_in_window",
    ]


def test_empty_store_and_validation(store: Store) -> None:
    report = price_optimization.price_optimization_report(store, as_of="2026-04-01T00:00:00Z")
    assert report["assets"] == []
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert price_optimization.price_optimization_rows(report) == []
    for kwargs in (
        {"window_days": 6},
        {"window_days": 3651},
        {"window_days": True},
        {"window_days": 10**5000},
        {"elasticity_window_days": 0},
        {"max_change_percent": 7},
        {"max_change_percent": 55},
        {"limit": 0},
        {"limit": 1001},
        {"limit": 10**5000},
    ):
        with raises_code(ValidationError, "bad_int"):
            price_optimization.price_optimization_report(store, **kwargs)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        price_optimization.price_optimization_report(store, as_of="2026-04-01T00:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        price_optimization.price_optimization_report(store, as_of=datetime(2026, 4, 1))
    aware = price_optimization.price_optimization_report(
        store, as_of=datetime(2026, 4, 1, tzinfo=UTC)
    )
    assert aware["as_of"] == "2026-04-01T00:00:00Z"
    with raises_code(NotFoundError, "depot_not_found"):
        price_optimization.price_optimization_report(store, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        price_optimization.price_optimization_report(store, category_code="NOPE")
    with raises_code(ValidationError, "bad_code"):
        price_optimization.price_optimization_report(store, depot_code="bad code!")
    with raises_code(ValidationError, "bad_report"):
        price_optimization.price_optimization_rows({})
    with raises_code(ValidationError, "bad_report"):
        price_optimization.price_optimization_rows({"assets": [{"asset_code": "X-1"}]})
