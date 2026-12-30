"""Depot revenue trend: exact monthly series, split and trend figures."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_reservation,
    raises_code,
)
from kitward.depot_revenue_trend import (
    depot_revenue_trend,
    depot_revenue_trend_report,
    depot_revenue_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-05-01T00:00:00Z"


def _hire(
    store: Store,
    customer_id: int,
    asset_ids: list[int],
    at: str,
    charges: list[tuple[str, int, str]],
) -> None:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10000) for asset_id in asset_ids],
        starts_at=at,
        ends_at="2027-01-01T09:00:00Z",
        status="fulfilled",
        quoted_cents=10000,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation_id, at, at, at, at),
    )
    rental_id = int(cursor.lastrowid or 0)
    for kind, cents, charged_at in charges:
        insert_charge(store, rental_id, kind, cents, charged_at)
    store.connection.commit()


@pytest.fixture
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", south, power)
    insert_asset(store, "SAW-1", east, power)
    customer = insert_customer(store, "ACME")
    for month, north_cents, south_cents in (
        ("01", 10000, 40000),
        ("02", 20000, 30000),
        ("03", 30000, 20000),
        ("04", 40000, 10000),
    ):
        at = f"2026-{month}-10T09:00:00Z"
        _hire(store, customer, [gen], at, [("rental", north_cents, at)])
        _hire(store, customer, [drill], at, [("rental", south_cents, at)])
    _hire(store, customer, [], "2026-02-10T09:00:00Z", [("other", 777, "2026-02-10T09:00:00Z")])
    _hire(store, customer, [], "2026-03-10T09:00:00Z", [("other", -777, "2026-03-10T09:00:00Z")])
    return store


def test_trend_exact(world: Store) -> None:
    before = audit_count(world)
    report = depot_revenue_trend_report(world, START, END)
    assert audit_count(world) == before
    rows = {entry["depot_code"]: entry for entry in report["depots"]}
    north, south = rows["NORTH"], rows["SOUTH"]
    assert [month["net_cents"] for month in north["months"]] == [10000, 20000, 30000, 40000]
    assert north["net_cents"] == south["net_cents"] == 100000
    assert north["rank"] == 1 and south["rank"] == 2
    assert north["direction"] == "improving" and south["direction"] == "declining"
    assert north["slope_cents_per_month"] == 10000.0
    assert north["intercept_cents"] == 10000.0
    assert south["slope_cents_per_month"] == -10000.0
    assert north["momentum_cents"] == 40000 and north["momentum_percent"] == 133.33
    assert south["momentum_cents"] == -40000 and south["momentum_percent"] == -57.14
    assert north["mean_monthly_net_cents"] == 25000.0
    assert north["volatility_cents"] == 11180.34
    assert north["coefficient_of_variation_percent"] == 44.72
    assert north["peak_month"] == "2026-04" and north["trough_month"] == "2026-01"
    assert north["growth_streak_months"] == 3 and south["decline_streak_months"] == 3
    assert north["net_share_percent"] == 50.0
    assert north["first_half_share_percent"] == 29.77
    assert north["second_half_share_percent"] == 70.55
    assert north["share_change_points"] == 40.78
    assert south["share_change_points"] == -39.23
    assert "share_falling" in south["reasons"] and "declining" in south["reasons"]
    assert [m["share_of_fleet_net_percent"] for m in north["months"]] == [
        20.0,
        39.39,
        60.95,
        80.0,
    ]
    assert north["months"][-1]["cumulative_net_cents"] == 100000
    assert north["core_cents"] == 100000 and north["rental_cents"] == 100000
    east = rows["EAST"]
    assert east["direction"] == "insufficient_data" and east["rank"] == 4
    assert east["reasons"] == ["no_revenue", "inactive_depot"]
    unattributed = rows["unattributed"]
    assert unattributed["net_cents"] == 0
    assert unattributed["gross_revenue_cents"] == unattributed["credits_cents"] == 777
    assert unattributed["direction"] == "declining"
    assert "credits_high" in unattributed["reasons"]
    fleet = report["fleet_months"]
    assert [month["net_cents"] for month in fleet] == [50000, 50777, 49223, 50000]
    assert [month["change_percent"] for month in fleet] == [None, 1.55, -3.06, 1.58]
    assert [month["active_depot_count"] for month in fleet] == [2, 2, 2, 2]
    totals = report["totals"]
    assert totals["gross_revenue_cents"] == 200777
    assert totals["credits_cents"] == 777
    assert totals["net_cents"] == 200000
    assert totals["charge_count"] == 10
    assert totals["rental_cents"] == 200000 and totals["other_cents"] == 0
    assert totals["unattributed_net_cents"] == 0
    assert totals["direction_counts"] == {
        "improving": 1,
        "stable": 0,
        "declining": 2,
        "insufficient_data": 1,
    }
    assert totals["top_depot"] == "NORTH"
    assert sum(entry["net_cents"] for entry in report["depots"]) == totals["net_cents"]


def test_cross_depot_split_exact(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", south, power)
    customer = insert_customer(store, "ACME")
    at = "2026-02-10T09:00:00Z"
    _hire(
        store,
        customer,
        [drill, gen],
        at,
        [("rental", 30001, at), ("damage", -1001, at), ("other", 1, at)],
    )
    report = depot_revenue_trend_report(store, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    rows = {entry["depot_code"]: entry for entry in report["depots"]}
    # Remainder cents land on the first line by depot code: NORTH.
    assert rows["NORTH"]["gross_revenue_cents"] == 15002
    assert rows["NORTH"]["credits_cents"] == 501
    assert rows["NORTH"]["net_cents"] == 14501
    assert rows["NORTH"]["core_cents"] == 15001
    assert rows["NORTH"]["friction_cents"] == -501
    assert rows["SOUTH"]["gross_revenue_cents"] == 15000
    assert rows["SOUTH"]["credits_cents"] == 500
    assert rows["SOUTH"]["net_cents"] == 14500
    # The one-cent charge leaves SOUTH a zero share, still touched.
    assert rows["SOUTH"]["other_cents"] == 0
    assert rows["SOUTH"]["charge_count"] == 3
    assert rows["SOUTH"]["rental_count"] == 1
    assert rows["NORTH"]["direction"] == "insufficient_data"
    assert rows["NORTH"]["slope_cents_per_month"] is None
    assert report["totals"]["net_cents"] == 29001
    assert report["totals"]["charge_count"] == 3
    assert report["fleet_months"][0]["charge_count"] == 3


def test_partial_months_and_filters(world: Store) -> None:
    report = depot_revenue_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert report["totals"]["net_cents"] == 50777
    single = depot_revenue_trend(world, "SOUTH", START, END)
    assert single["depot"]["rank"] == 2
    assert single["totals"]["net_cents"] == 200000
    filtered = depot_revenue_trend_report(world, START, END, depot_code="unattributed")
    assert [entry["depot_code"] for entry in filtered["depots"]] == ["unattributed"]
    assert filtered["totals"]["net_cents"] == 200000
    limited = depot_revenue_trend_report(world, START, END, limit=1)
    assert [entry["depot_code"] for entry in limited["depots"]] == ["NORTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["net_cents"] == 200000
    rows = depot_revenue_trend_rows(limited)
    assert len(rows) == 4
    assert rows[0]["depot_code"] == "NORTH" and rows[0]["month"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        depot_revenue_trend_rows({})
    with pytest.raises(NotFoundError):
        depot_revenue_trend(world, "NOPE", START, END)


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        depot_revenue_trend_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_revenue_trend_report(world, START, "2037-01-01T00:00:00Z")
    with raises_code(ValidationError, "bad_int"):
        depot_revenue_trend_report(world, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        depot_revenue_trend_report(world, START, END, limit=True)
    with raises_code(ValidationError, "bad_time"):
        depot_revenue_trend_report(world, "2026-01-01T00:00:00.500Z", END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: object) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        depot_revenue_trend_report(world, datetime(2026, 1, 1, tzinfo=OffsetLess()), END)
    offset = depot_revenue_trend_report(
        world, datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2))), END
    )
    assert offset["starts_at"] == "2025-12-31T22:00:00Z"


def test_empty(store: Store) -> None:
    report = depot_revenue_trend_report(store, START, END)
    assert report["depots"] == []
    assert report["totals"]["net_cents"] == 0
    assert report["totals"]["top_depot"] is None
    assert len(report["fleet_months"]) == 4
    with pytest.raises(NotFoundError):
        depot_revenue_trend_report(store, START, END, depot_code="unattributed")
