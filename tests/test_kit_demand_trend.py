"""Kit demand trend over calendar months, exact."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_demand_trend import (
    kit_demand_trend,
    kit_demand_trend_report,
    kit_demand_trend_rows,
)
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def insert_kit(store: Store, code: str, asset_ids: list[int]) -> int:
    cursor = store.connection.execute(
        "INSERT INTO kits(code, name, created_at) VALUES (?, ?, ?)",
        (code, f"Kit {code}", START),
    )
    kit_id = int(cursor.lastrowid or 0)
    for asset_id in asset_ids:
        store.connection.execute(
            "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)", (kit_id, asset_id)
        )
    return kit_id


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: KIT-A demand 2..12 days, KIT-B 12..2, KIT-EMPTY none.

    KIT-A is GEN-1 + DRILL-1 but only GEN-1 is ever hired, so every
    touching reservation is partial. KIT-B is SAW-1 + DRILL-1 and
    only SAW-1 is hired, so its reservations are partial too.
    which the overlap test exercises separately.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, power)
    drill = insert_asset(store, "DRILL-1", south, power)
    insert_kit(store, "KIT-A", [gen, drill])
    insert_kit(store, "KIT-B", [saw, drill])
    insert_kit(store, "KIT-EMPTY", [])
    for month, gen_days in enumerate((2, 4, 6, 8, 10, 12), start=1):
        saw_days = 14 - gen_days
        insert_reservation(
            store,
            customer,
            [(gen, 10000)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + gen_days:02d}T00:00:00Z",
            quoted_cents=gen_days * 10000,
        )
        insert_reservation(
            store,
            customer,
            [(saw, 2500)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + saw_days:02d}T00:00:00Z",
            quoted_cents=saw_days * 2500,
        )
    # Drafts and cancellations never count as demand.
    insert_reservation(
        store,
        customer,
        [(gen, 10000)],
        starts_at="2026-03-01T00:00:00Z",
        ends_at="2026-03-31T00:00:00Z",
        status="draft",
        quoted_cents=300000,
    )
    insert_reservation(
        store,
        customer,
        [(saw, 2500)],
        starts_at="2026-05-01T00:00:00Z",
        ends_at="2026-05-31T00:00:00Z",
        status="cancelled",
        quoted_cents=75000,
    )


def by_code(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["kit_code"]): row for row in rows}


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = kit_demand_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["totals"] == {
        "demand_seconds": 84 * DAY,
        "demand_component_days": 84.0,
        "distinct_component_demand_seconds": 84 * DAY,
        "distinct_component_assets": 3,
        "months_touched": 6,
        "complete_months": 6,
        "kits": 3,
        "kits_with_demand": 2,
        "empty_kits": 1,
        "fleet_direction": "stable",
        "fleet_slope_rate_per_month": -0.0016,
        "fleet_slope_percent_of_mean": -0.34,
        "direction_counts": {
            "strong_growth": 1,
            "growing": 0,
            "stable": 0,
            "declining": 0,
            "strong_decline": 1,
            "insufficient_data": 0,
            "no_demand": 1,
        },
        "fastest_growing_kit": "KIT-A",
        "steepest_declining_kit": "KIT-B",
    }
    months = report["months"]
    assert [month["label"] for month in months] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    assert [month["exposure_seconds"] for month in months] == [d * DAY for d in MONTH_DAYS]
    assert all(month["complete"] for month in months)
    assert [month["demand_seconds"] for month in months] == [14 * DAY] * 6
    assert [month["distinct_component_demand_seconds"] for month in months] == [14 * DAY] * 6
    assert [month["reservations"] for month in months] == [2] * 6
    assert [month["active_kits"] for month in months] == [2] * 6
    assert months[0]["name"] == "January"
    assert months[0]["rate"] == 0.4516  # 14/31
    assert months[1]["rate"] == 0.5  # 14/28

    entries = by_code(report["kits"])
    # Equal totals rank by code.
    assert [entry["kit_code"] for entry in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]
    kit_a = entries["KIT-A"]
    assert kit_a["rank"] == 1
    assert kit_a["kit_name"] == "Kit KIT-A"
    assert kit_a["component_count"] == 2
    assert kit_a["empty"] is False
    assert kit_a["has_unrentable_component"] is False
    assert kit_a["demand_seconds"] == 42 * DAY
    assert kit_a["demand_component_days"] == 42.0
    assert kit_a["share_percent"] == 50.0
    assert kit_a["reservations"] == 6
    assert kit_a["whole_kit_reservations"] == 0
    assert kit_a["partial_reservations"] == 6
    assert kit_a["mean_rate"] == 0.232  # 42/181
    assert kit_a["slope_rate_per_month"] == 0.0654
    assert kit_a["intercept_rate"] == 0.0681
    assert kit_a["slope_percent_of_mean"] == 28.19
    assert kit_a["direction"] == "strong_growth"
    assert kit_a["active_months"] == 6
    assert kit_a["longest_active_streak"] == 6
    assert kit_a["longest_silent_streak"] == 0
    assert kit_a["first_half_rate"] == 0.1333  # 12/90
    assert kit_a["second_half_rate"] == 0.3297  # 30/91
    assert kit_a["half_rate_change_percent"] == 147.25
    assert kit_a["first_half_share_percent"] == 28.57  # 12/42
    assert kit_a["second_half_share_percent"] == 71.43  # 30/42
    assert kit_a["share_shift_points"] == 42.86
    assert kit_a["recent_momentum_percent"] == 147.25
    assert kit_a["volatility_rate"] == 0.1119
    assert kit_a["coefficient_of_variation_percent"] == 48.29
    assert kit_a["peak_month"] == "2026-06"
    assert kit_a["peak_rate"] == 0.4  # 12/30
    assert kit_a["trough_month"] == "2026-01"
    assert kit_a["trough_rate"] == 0.0645  # 2/31
    assert kit_a["reasons"] == ["demand_growing", "share_gaining", "recent_surge", "never_whole"]
    assert [month["demand_seconds"] for month in kit_a["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert kit_a["months"][0]["share_percent"] == 14.29  # 2/14
    assert kit_a["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in kit_a["months"]] == [1] * 6
    assert [month["whole_kit_reservations"] for month in kit_a["months"]] == [0] * 6
    assert [month["partial_reservations"] for month in kit_a["months"]] == [1] * 6
    assert [month["reservation_lines"] for month in kit_a["months"]] == [1] * 6
    assert [month["active_components"] for month in kit_a["months"]] == [1] * 6

    kit_b = entries["KIT-B"]
    assert kit_b["rank"] == 2
    assert kit_b["component_count"] == 2
    assert kit_b["demand_seconds"] == 42 * DAY
    assert kit_b["whole_kit_reservations"] == 0  # DRILL-1 never hired
    assert kit_b["partial_reservations"] == 6
    assert kit_b["slope_rate_per_month"] == -0.067
    assert kit_b["intercept_rate"] == 0.4005
    assert kit_b["slope_percent_of_mean"] == -28.87
    assert kit_b["direction"] == "strong_decline"
    assert kit_b["first_half_rate"] == 0.3333  # 30/90
    assert kit_b["second_half_rate"] == 0.1319  # 12/91
    assert kit_b["half_rate_change_percent"] == -60.44
    assert kit_b["share_shift_points"] == -42.86
    assert kit_b["recent_momentum_percent"] == -60.44
    assert kit_b["volatility_rate"] == 0.115
    assert kit_b["coefficient_of_variation_percent"] == 49.36
    assert kit_b["peak_month"] == "2026-01"
    assert kit_b["peak_rate"] == 0.3871  # 12/31
    assert kit_b["trough_month"] == "2026-06"
    assert kit_b["trough_rate"] == 0.0667  # 2/30
    assert kit_b["reasons"] == ["demand_declining", "share_losing", "recent_drop", "never_whole"]

    empty = entries["KIT-EMPTY"]
    assert empty["rank"] == 3
    assert empty["component_count"] == 0
    assert empty["empty"] is True
    assert empty["demand_seconds"] == 0
    assert empty["share_percent"] == 0.0
    assert empty["direction"] == "no_demand"
    assert empty["slope_rate_per_month"] == 0.0
    assert empty["slope_percent_of_mean"] is None
    assert empty["half_rate_change_percent"] is None
    assert empty["recent_momentum_percent"] is None
    assert empty["coefficient_of_variation_percent"] is None
    assert empty["peak_month"] is None
    assert empty["reservations"] == 0
    assert empty["reasons"] == ["empty"]
    # Kit months reconcile to the fleet month and the total.
    for position in range(6):
        assert (
            sum(entry["months"][position]["demand_seconds"] for entry in entries.values())
            == 14 * DAY
        )
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_shared_component_counts_in_both_kits_once_distinct(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", depot, category)
    saw = insert_asset(store, "SAW-1", depot, category)
    drill = insert_asset(store, "DRILL-1", depot, category, status="retired")
    insert_kit(store, "KIT-A", [gen, drill])
    insert_kit(store, "KIT-B", [saw, drill])
    # One whole-kit hire for KIT-A in January; the shared drill also
    # gives KIT-B partial demand, but distinct demand counts it once.
    insert_reservation(
        store,
        customer,
        [(gen, 10000), (drill, 4000)],
        starts_at="2026-01-01T00:00:00Z",
        ends_at="2026-01-11T00:00:00Z",
        quoted_cents=140000,
    )
    report = kit_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["totals"]["demand_seconds"] == 30 * DAY  # 20 attributed to A, 10 to B
    assert report["totals"]["distinct_component_demand_seconds"] == 20 * DAY
    entries = by_code(report["kits"])
    kit_a = entries["KIT-A"]
    assert kit_a["demand_seconds"] == 20 * DAY
    assert kit_a["share_percent"] == 66.67
    assert kit_a["whole_kit_reservations"] == 1
    assert kit_a["partial_reservations"] == 0
    assert kit_a["has_unrentable_component"] is True
    assert kit_a["months"][0]["active_components"] == 2
    assert kit_a["months"][0]["reservation_lines"] == 2
    assert "unrentable_component" in kit_a["reasons"]
    kit_b = entries["KIT-B"]
    assert kit_b["demand_seconds"] == 10 * DAY
    assert kit_b["share_percent"] == 33.33
    assert kit_b["whole_kit_reservations"] == 0
    assert kit_b["partial_reservations"] == 1
    assert report["months"][0]["demand_seconds"] == 30 * DAY
    assert report["months"][0]["distinct_component_demand_seconds"] == 20 * DAY
    assert report["months"][0]["reservations"] == 1
    assert report["months"][0]["active_kits"] == 2


def test_kit_filter_limit_and_single(store: Store) -> None:
    seed_world(store)
    filtered = kit_demand_trend_report(store, START, END, kit_code="KIT-B")
    assert [entry["kit_code"] for entry in filtered["kits"]] == ["KIT-B"]
    assert filtered["kits"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["demand_seconds"] == 84 * DAY
    assert filtered["totals"]["kits"] == 3
    with raises_code(NotFoundError, "kit_not_found"):
        kit_demand_trend_report(store, START, END, kit_code="NOPE")

    limited = kit_demand_trend_report(store, START, END, limit=1)
    assert [entry["kit_code"] for entry in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY
    assert limited["totals"]["kits"] == 3

    single = kit_demand_trend(store, "KIT-A", START, END)
    assert single["rank"] == 1
    assert single["direction"] == "strong_growth"
    assert single["fleet_demand_seconds"] == 84 * DAY
    assert single["distinct_component_demand_seconds"] == 84 * DAY
    quiet = kit_demand_trend(store, "KIT-EMPTY", START, END)
    assert quiet["direction"] == "no_demand"
    assert quiet["reasons"] == ["empty"]
    with raises_code(NotFoundError, "kit_not_found"):
        kit_demand_trend(store, "NOPE", START, END)

    rows = kit_demand_trend_rows(kit_demand_trend_report(store, START, END))
    assert len(rows) == 18  # three kits by six months
    assert rows[0] == {
        "kit_code": "KIT-A",
        "rank": 1,
        "direction": "strong_growth",
        "label": "2026-01",
        "demand_seconds": 2 * DAY,
        "demand_component_days": 2.0,
        "rate": 0.0645,
        "share_percent": 14.29,
        "reservations": 1,
        "whole_kit_reservations": 0,
        "partial_reservations": 1,
        "reservation_lines": 1,
        "active_components": 1,
    }
    assert sum(row["demand_seconds"] for row in rows) == 84 * DAY
    with raises_code(ValidationError, "bad_report"):
        kit_demand_trend_rows({})
    with raises_code(ValidationError, "bad_report"):
        kit_demand_trend_rows({"kits": [{"kit_code": "X"}]})


def test_partial_months_and_insufficient_data(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", depot, category)
    insert_kit(store, "KIT-A", [gen])
    # One hire crossing the month boundary inside a partial window.
    insert_reservation(
        store,
        customer,
        [(gen, 10000)],
        starts_at="2026-01-30T00:00:00Z",
        ends_at="2026-02-02T00:00:00Z",
        quoted_cents=30000,
    )
    report = kit_demand_trend_report(store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert [month["exposure_seconds"] for month in report["months"]] == [17 * DAY, 14 * DAY]
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert report["totals"]["complete_months"] == 0
    assert report["totals"]["demand_seconds"] == 3 * DAY
    kit_a = report["kits"][0]
    assert [month["demand_seconds"] for month in kit_a["months"]] == [2 * DAY, DAY]
    assert kit_a["months"][0]["rate"] == 0.1176  # 2/17
    assert kit_a["months"][1]["rate"] == 0.0714  # 1/14
    assert [month["whole_kit_reservations"] for month in kit_a["months"]] == [1, 1]
    assert kit_a["reservations"] == 1  # one hire touching both months
    assert kit_a["direction"] == "insufficient_data"  # under three months
    assert kit_a["recent_momentum_percent"] is None
    assert kit_a["first_half_share_percent"] == 100.0
    assert kit_a["second_half_share_percent"] == 100.0
    assert kit_a["share_shift_points"] == 0.0
    assert kit_a["peak_month"] == "2026-01"
    assert kit_a["trough_month"] == "2026-02"


def test_empty_store(store: Store) -> None:
    report = kit_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["kits"] == []
    assert report["totals"]["demand_seconds"] == 0
    assert report["totals"]["distinct_component_demand_seconds"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_demand"
    assert report["totals"]["fastest_growing_kit"] is None
    assert report["totals"]["steepest_declining_kit"] is None
    assert kit_demand_trend_rows(report) == []


def test_validation(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_time"):
        kit_demand_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        kit_demand_trend_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        kit_demand_trend_report(store, datetime(2026, 1, 1, microsecond=1, tzinfo=UTC), END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        kit_demand_trend_report(store, datetime(2026, 1, 1, tzinfo=OffsetLess()), END)
    with raises_code(ValidationError, "bad_time"):
        kit_demand_trend_report(store, 20260101, END)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_window"):
        kit_demand_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        kit_demand_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        kit_demand_trend_report(store, START, "2037-01-01T00:00:00Z")
    for bad_limit in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_demand_trend_report(store, START, END, limit=bad_limit)
    # An offset instant naming the same window answers identically.
    shifted = kit_demand_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = kit_demand_trend_report(store, START, END)
    assert shifted == plain


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = kit_demand_trend_report(store, START, END, limit=limit)
    assert len(report["kits"]) == limit
    assert report["totals"]["demand_seconds"] == 84 * DAY
