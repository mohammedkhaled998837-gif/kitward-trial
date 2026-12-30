"""Asset maintenance trend over calendar months, exact."""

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
from kitward.asset_maintenance_trend import (
    asset_maintenance_trend,
    asset_maintenance_trend_report,
    asset_maintenance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
GEN_DONE = (0, 0, 1, 1, 2, 2)
SAW_DONE = (2, 2, 1, 1, 0, 0)


def order(store: Store, asset: int, month: int, day: int, status: str, cost_cents: int) -> None:
    """One one-day order starting on the given day."""
    insert_maintenance_order(
        store,
        asset,
        f"2026-{month:02d}-{day:02d}T00:00:00Z",
        status,
        cost_cents,
        ends_at=f"2026-{month:02d}-{day + 1:02d}T00:00:00Z",
    )


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    for month in range(1, 7):
        for index in range(GEN_DONE[month - 1]):
            order(store, gen, month, 10 + index, "done", 10000)
        for index in range(SAW_DONE[month - 1]):
            order(store, saw, month, 10 + index, "done", 5000)
    # Cancelled money never enters done or committed cost.
    order(store, gen, 2, 20, "cancelled", 9999)
    # Scheduled in June, planned end passed by the window end: open
    # and overdue, its cost committed in June.
    insert_maintenance_order(
        store,
        gen,
        "2026-06-20T00:00:00Z",
        "scheduled",
        7000,
        ends_at="2026-06-22T00:00:00Z",
    )
    # Future in-progress work: open beside the trend, not in it.
    insert_maintenance_order(
        store,
        gen,
        "2026-07-02T00:00:00Z",
        "in_progress",
        8000,
        ends_at="2026-07-04T00:00:00Z",
    )
    store.connection.commit()


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["asset_code"]: entry for entry in report["assets"]}


def test_rising_and_falling_assets_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = asset_maintenance_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["expensive_cost_cents"] == 50000
    entries = by_code(report)
    gen, saw, idle = entries["GEN-1"], entries["SAW-1"], entries["IDLE-1"]

    assert [m["done_cost_cents"] for m in gen["months"]] == [
        0,
        0,
        10000,
        10000,
        20000,
        20000,
    ]
    assert gen["orders"] == 8 and gen["done"] == 6
    assert gen["cancelled"] == 1 and gen["scheduled"] == 1
    assert gen["done_cost_cents"] == 60000
    assert gen["committed_cost_cents"] == 7000
    assert gen["average_cost_per_done_cents"] == 10000.0
    assert gen["max_cost_cents"] == 10000
    assert gen["share_of_done_cost_percent"] == 66.67 and gen["rank"] == 1
    assert gen["kinds"] == {"service": 6}
    assert gen["slope_cents_per_month"] == 4571.43
    assert gen["intercept_cents"] == -1428.57
    assert gen["slope_percent_of_mean"] == 45.71
    assert gen["mean_monthly_done_cost_cents"] == 10000.0
    assert gen["direction"] == "strong_rising"
    assert gen["first_half_done_cost_cents"] == 10000
    assert gen["second_half_done_cost_cents"] == 50000
    assert gen["half_cost_change_percent"] == 400.0
    assert gen["recent_momentum_percent"] == 400.0
    assert gen["peak_month"] == "2026-05" and gen["peak_done_cost_cents"] == 20000
    assert gen["trough_month"] == "2026-01" and gen["trough_done_cost_cents"] == 0
    assert gen["longest_active_streak"] == 4 and gen["longest_quiet_streak"] == 2
    assert gen["downtime_seconds"] == 6 * 86400 and gen["downtime_days"] == 6.0
    assert gen["downtime_percent"] == 3.31
    assert gen["months"][2]["downtime_percent"] == 3.23
    assert gen["months"][4]["downtime_percent"] == 6.45
    assert gen["open_orders"] == 2 and gen["open_overdue"] == 1
    assert gen["open_committed_cents"] == 15000
    assert gen["reasons"] == ["cost_rising", "cancelled_present", "open_overdue"]

    assert [m["done_cost_cents"] for m in saw["months"]] == [
        10000,
        10000,
        5000,
        5000,
        0,
        0,
    ]
    assert saw["done_cost_cents"] == 30000 and saw["rank"] == 2
    assert saw["slope_cents_per_month"] == -2285.71
    assert saw["intercept_cents"] == 10714.29
    assert saw["slope_percent_of_mean"] == -45.71
    assert saw["direction"] == "strong_falling"
    assert saw["half_cost_change_percent"] == -80.0
    assert saw["recent_momentum_percent"] == -80.0
    assert saw["share_of_done_cost_percent"] == 33.33
    assert saw["downtime_seconds"] == 6 * 86400
    assert saw["months"][1]["downtime_percent"] == 7.14
    assert saw["reasons"] == ["cost_falling"]

    assert idle["direction"] == "no_maintenance"
    assert idle["reasons"] == ["no_maintenance"]
    assert idle["average_cost_per_done_cents"] is None
    assert idle["slope_cents_per_month"] is None
    assert idle["share_of_done_cost_percent"] == 0.0
    assert idle["peak_month"] is None

    totals = report["totals"]
    assert totals["orders"] == 14 and totals["done"] == 12
    assert totals["scheduled"] == 1 and totals["cancelled"] == 1
    assert totals["done_cost_cents"] == 90000
    assert totals["committed_cost_cents"] == 7000
    assert totals["downtime_seconds"] == 12 * 86400
    assert totals["open_orders"] == 2 and totals["open_overdue"] == 1
    assert totals["open_committed_cents"] == 15000
    assert totals["fleet_direction"] == "strong_rising"
    assert totals["fleet_slope_cents_per_month"] == 2285.71
    assert totals["fleet_slope_percent_of_mean"] == 15.24
    assert totals["fastest_rising_asset"] == "GEN-1"
    assert totals["direction_counts"]["strong_rising"] == 1
    assert totals["direction_counts"]["strong_falling"] == 1
    assert totals["direction_counts"]["no_maintenance"] == 1
    assert [m["done_cost_cents"] for m in report["months"]] == [
        10000,
        10000,
        15000,
        15000,
        20000,
        20000,
    ]
    assert all(m["complete"] for m in report["months"])


def test_filters_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = asset_maintenance_trend_report(store, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "IDLE-1"]
    assert north["totals"]["done_cost_cents"] == 60000
    tool = asset_maintenance_trend_report(store, START, END, category_code="TOOL")
    assert [e["asset_code"] for e in tool["assets"]] == ["SAW-1"]
    limited = asset_maintenance_trend_report(store, START, END, limit=1)
    assert [e["asset_code"] for e in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["done_cost_cents"] == 90000

    single = asset_maintenance_trend(store, "SAW-1", START, END)
    assert single["rank"] == 2 and single["fleet_done_cost_cents"] == 90000
    with raises_code(NotFoundError, "asset_not_found"):
        asset_maintenance_trend(store, "NOPE-1", START, END)

    rows = asset_maintenance_trend_rows(asset_maintenance_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["done"]) for row in rows) == 12
    assert sum(int(row["done_cost_cents"]) for row in rows) == 90000
    assert sum(int(row["downtime_seconds"]) for row in rows) == 12 * 86400
    assert rows[0]["asset_code"] == "GEN-1" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        asset_maintenance_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_maintenance_trend_rows({})


def test_downtime_merges_and_splits_across_months(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "AAA-1", north, category)
    # Started before the window: downtime inside counts, the order
    # and its cost do not.
    insert_maintenance_order(
        store,
        asset,
        "2025-12-31T00:00:00Z",
        "done",
        5000,
        ends_at="2026-01-02T00:00:00Z",
    )
    # Two overlapping done orders across the month boundary.
    insert_maintenance_order(
        store,
        asset,
        "2026-01-30T00:00:00Z",
        "done",
        30000,
        ends_at="2026-02-02T00:00:00Z",
    )
    insert_maintenance_order(
        store,
        asset,
        "2026-01-31T00:00:00Z",
        "done",
        10000,
        ends_at="2026-02-01T00:00:00Z",
    )
    order(store, asset, 2, 10, "scheduled", 4000)
    order(store, asset, 2, 12, "cancelled", 999)
    store.connection.commit()

    report = asset_maintenance_trend_report(store, START, "2026-03-01T00:00:00Z")
    entry = by_code(report)["AAA-1"]
    assert entry["orders"] == 4 and entry["done"] == 2
    assert entry["done_cost_cents"] == 40000
    assert entry["average_cost_per_done_cents"] == 20000.0
    assert entry["max_cost_cents"] == 30000
    assert entry["committed_cost_cents"] == 4000
    # January: one day from the December order plus two merged days
    # at the boundary; February: one merged day. Overlap once.
    assert [m["downtime_seconds"] for m in entry["months"]] == [3 * 86400, 86400]
    assert entry["downtime_seconds"] == 4 * 86400
    assert entry["direction"] == "insufficient_data"
    assert entry["slope_cents_per_month"] is None
    assert entry["reasons"] == ["cancelled_present", "open_overdue"]
    assert entry["open_orders"] == 1 and entry["open_overdue"] == 1
    assert report["totals"]["done_cost_cents"] == 40000
    assert [m["complete"] for m in report["months"]] == [True, True]


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = asset_maintenance_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [m["label"] for m in report["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in report["months"]] == [False, True, False]
    # Orders starting in the window: SAW Feb/Mar done, GEN Mar
    # done plus the February cancellation; January orders predate it.
    assert report["totals"]["orders"] == 5 and report["totals"]["done"] == 4
    assert report["totals"]["done_cost_cents"] == 25000
    offset = asset_maintenance_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = asset_maintenance_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = asset_maintenance_trend_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["done"] == 0
    assert report["totals"]["done_cost_cents"] == 0
    assert report["totals"]["fastest_rising_asset"] is None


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
        asset_maintenance_trend_report(store, starts, ends)


def test_validation_filters_and_limit(store: Store) -> None:
    seed_world(store)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_maintenance_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_maintenance_trend_report(store, START, END, category_code="NOPE")
    for limit in (0, -1, True):
        with raises_code(ValidationError, "bad_int"):
            asset_maintenance_trend_report(store, START, END, limit=limit)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        asset_maintenance_trend_report(store, START, END, limit=10**5000)
