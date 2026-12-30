"""Depot maintenance trend over calendar months, exact."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_depot,
    insert_maintenance_order,
    raises_code,
)
from kitward.depot_maintenance_trend import (
    depot_maintenance_trend,
    depot_maintenance_trend_report,
    depot_maintenance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
NORTH_DONE = (0, 0, 1, 1, 2, 2)
SOUTH_DONE = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    insert_asset(store, "OLD-1", west, power, status="retired")
    for month in range(1, 7):
        for asset, done_count in ((gen, NORTH_DONE[month - 1]), (saw, SOUTH_DONE[month - 1])):
            for index in range(2):
                done = index < done_count
                insert_maintenance_order(
                    store,
                    asset,
                    f"2026-{month:02d}-10T00:00:00Z",
                    "done" if done else "cancelled",
                    10000 if done else 3000,
                    ends_at=f"2026-{month:02d}-12T00:00:00Z",
                )
    # One generator order still open past its booked end at 1 July.
    insert_maintenance_order(
        store,
        gen,
        "2026-06-20T00:00:00Z",
        "scheduled",
        4000,
        ends_at="2026-06-22T00:00:00Z",
    )
    store.connection.commit()


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["depot_code"]: entry for entry in report["depots"]}


def test_worsening_and_improving_depots_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = depot_maintenance_trend_report(store, START, END)
    assert audit_count(store) == before
    entries = by_code(report)
    north, south = entries["NORTH"], entries["SOUTH"]
    east, west = entries["EAST"], entries["WEST"]

    assert [m["done_cost_cents"] for m in north["months"]] == [
        0,
        0,
        10000,
        10000,
        20000,
        20000,
    ]
    assert north["orders"] == 13 and north["done"] == 6 and north["cancelled"] == 6
    assert north["scheduled"] == 1 and north["in_progress"] == 0 and north["open_orders"] == 1
    assert north["resolved"] == 12
    assert north["completion_rate_percent"] == 50.0
    assert north["cancellation_rate_percent"] == 50.0
    assert north["done_cost_cents"] == 60000 and north["average_done_cost_cents"] == 10000.0
    assert north["open_cost_cents"] == 4000 and north["cancelled_cost_cents"] == 18000
    assert north["share_of_done_cost_percent"] == 50.0 and north["rank"] == 1
    assert north["cost_per_rentable_asset_cents"] == 30000.0
    assert north["downtime_seconds"] == 7 * 2 * 86400
    assert north["max_downtime_seconds"] == 2 * 86400
    assert north["assets"] == 1 and north["kinds"] == 1
    assert north["open_overdue"] == 1 and north["open_overdue_max_seconds"] == 9 * 86400
    assert north["mean_monthly_done_cost_cents"] == 10000.0
    assert north["slope_cents_per_month"] == 4571.43
    assert north["intercept_cents"] == -1428.57
    assert north["slope_percent_of_mean"] == 45.71
    assert north["direction"] == "strong_worsening"
    assert north["first_half_mean_done_cost_cents"] == 3333.33
    assert north["second_half_mean_done_cost_cents"] == 16666.67
    assert north["half_change_cents"] == 13333.33 and north["half_change_percent"] == 400.0
    assert north["recent_momentum_cents"] == 13333.33
    assert north["peak_month"] == "2026-05" and north["peak_done_cost_cents"] == 20000
    assert north["trough_month"] == "2026-01" and north["trough_done_cost_cents"] == 0
    assert north["active_months"] == 6 and north["months_with_done"] == 4
    assert north["longest_active_streak"] == 6 and north["longest_quiet_streak"] == 0
    assert north["fleet_assets"] == 2 and north["rentable_assets"] == 2
    assert north["reasons"] == [
        "cost_worsening",
        "high_cancellation",
        "single_asset",
        "open_overdue",
    ]

    assert [m["done_cost_cents"] for m in south["months"]] == [
        20000,
        20000,
        10000,
        10000,
        0,
        0,
    ]
    assert south["orders"] == 12 and south["done"] == 6 and south["cancelled"] == 6
    assert south["done_cost_cents"] == 60000 and south["open_cost_cents"] == 0
    assert south["slope_cents_per_month"] == -4571.43
    assert south["slope_percent_of_mean"] == -45.71
    assert south["direction"] == "strong_improvement"
    assert south["half_change_cents"] == -13333.33 and south["half_change_percent"] == -80.0
    assert south["peak_month"] == "2026-01" and south["trough_month"] == "2026-05"
    assert south["cost_per_rentable_asset_cents"] == 60000.0 and south["rank"] == 2
    assert south["reasons"] == ["cost_improving", "high_cancellation", "single_asset"]

    assert east["active"] is False and east["direction"] == "no_orders"
    assert east["reasons"] == ["inactive_depot", "no_orders", "no_rentable_assets"]
    assert east["completion_rate_percent"] is None and east["rank"] == 3
    assert west["fleet_assets"] == 1 and west["rentable_assets"] == 0 and west["rank"] == 4
    assert west["reasons"] == ["no_orders", "no_rentable_assets"]
    assert west["cost_per_rentable_asset_cents"] is None

    totals = report["totals"]
    assert totals["orders"] == 25 and totals["done"] == 12 and totals["cancelled"] == 12
    assert totals["scheduled"] == 1 and totals["resolved"] == 24
    assert totals["completion_rate_percent"] == 50.0
    assert totals["done_cost_cents"] == 120000 and totals["open_cost_cents"] == 4000
    assert totals["cancelled_cost_cents"] == 36000
    assert totals["downtime_seconds"] == 13 * 2 * 86400 and totals["open_overdue"] == 1
    assert totals["depots"] == 4 and totals["active_depots"] == 3
    assert totals["depots_with_orders"] == 2
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_cents_per_month"] == 0.0
    assert totals["fastest_worsening_depot"] == "NORTH"
    assert totals["highest_cost_depot"] == "NORTH"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_orders"] == 2
    assert [m["done_cost_cents"] for m in report["months"]] == [20000] * 6
    assert all(m["complete"] for m in report["months"])


def test_category_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    power = depot_maintenance_trend_report(store, START, END, category_code="POWER")
    entries = by_code(power)
    assert entries["NORTH"]["orders"] == 13 and entries["NORTH"]["done_cost_cents"] == 60000
    assert entries["SOUTH"]["direction"] == "no_orders"
    assert power["totals"]["orders"] == 13 and power["totals"]["done_cost_cents"] == 60000
    assert power["totals"]["open_overdue"] == 1
    limited = depot_maintenance_trend_report(store, START, END, limit=1)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["done_cost_cents"] == 120000

    single = depot_maintenance_trend(store, "SOUTH", START, END)
    assert single["rank"] == 2 and single["fleet_done_cost_cents"] == 120000
    with raises_code(NotFoundError, "depot_not_found"):
        depot_maintenance_trend(store, "NOPE", START, END)

    rows = depot_maintenance_trend_rows(depot_maintenance_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(int(row["orders"]) for row in rows) == 25
    assert sum(int(row["done_cost_cents"]) for row in rows) == 120000
    assert rows[0]["depot_code"] == "NORTH" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        depot_maintenance_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_maintenance_trend_rows({})


def test_open_overdue_before_window_and_no_done_cost(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    # Open since December, booked to end 20 December: overdue at the
    # window end, but its start is outside the cohort months.
    insert_maintenance_order(
        store,
        gen,
        "2025-12-18T00:00:00Z",
        "in_progress",
        9000,
        ends_at="2025-12-20T00:00:00Z",
    )
    # Two ordered months, nothing finished: no done cost to trend.
    insert_maintenance_order(
        store,
        gen,
        "2026-01-10T00:00:00Z",
        "cancelled",
        3000,
        ends_at="2026-01-12T00:00:00Z",
    )
    insert_maintenance_order(
        store,
        gen,
        "2026-02-10T00:00:00Z",
        "scheduled",
        5000,
        ends_at="2026-02-25T00:00:00Z",
    )
    store.connection.commit()
    report = depot_maintenance_trend_report(store, START, "2026-03-01T00:00:00Z")
    north_entry = by_code(report)["NORTH"]
    assert north_entry["orders"] == 2 and north_entry["done"] == 0
    assert north_entry["direction"] == "no_done_cost"
    assert north_entry["slope_cents_per_month"] == 0.0
    assert north_entry["slope_percent_of_mean"] is None
    assert north_entry["peak_month"] is None and north_entry["average_done_cost_cents"] is None
    # The February order runs fifteen days: severe downtime, and both
    # open orders are overdue at 1 March (71 and 4 days).
    assert north_entry["max_downtime_seconds"] == 15 * 86400
    assert north_entry["open_overdue"] == 2
    assert north_entry["open_overdue_max_seconds"] == 71 * 86400
    assert north_entry["reasons"] == ["no_done_cost", "severe_downtime", "open_overdue"]
    assert report["totals"]["highest_cost_depot"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = depot_maintenance_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [m["label"] for m in report["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in report["months"]] == [False, True, False]
    # February and early-March starts: NORTH done 0+1, SOUTH done 2+1.
    assert report["totals"]["orders"] == 8 and report["totals"]["done"] == 4
    assert report["totals"]["done_cost_cents"] == 40000
    offset = depot_maintenance_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = depot_maintenance_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = depot_maintenance_trend_report(store, START, END)
    assert report["depots"] == []
    assert report["totals"]["orders"] == 0
    assert report["totals"]["completion_rate_percent"] is None
    assert report["totals"]["fastest_worsening_depot"] is None
    assert report["totals"]["highest_cost_depot"] is None


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


@pytest.mark.parametrize(
    "starts,ends,code",
    [
        ("2026-01-01T00:00:00.5Z", END, "bad_time"),
        (datetime(2026, 1, 1), END, "bad_time"),
        (datetime(2026, 1, 1, tzinfo=_Offsetless()), END, "bad_time"),
        (END, START, "bad_window"),
        (START, START, "bad_window"),
        ("2020-01-01T00:00:00Z", "2031-01-01T00:00:00Z", "bad_window"),
    ],
)
def test_validation(store: Store, starts: Any, ends: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        depot_maintenance_trend_report(store, starts, ends)


def test_validation_filters_and_limit(store: Store) -> None:
    seed_world(store)
    with raises_code(NotFoundError, "category_not_found"):
        depot_maintenance_trend_report(store, START, END, category_code="NOPE")
    for limit in (0, -1, True):
        with raises_code(ValidationError, "bad_int"):
            depot_maintenance_trend_report(store, START, END, limit=limit)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        depot_maintenance_trend_report(store, START, END, limit=10**5000)
