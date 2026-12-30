"""Weekly utilization trend: exact seconds, points and idle assets.

The anchor is Wednesday 2026-03-04, so four complete weeks run from
Monday 2026-02-02 to Monday 2026-03-02. A week is 604,800 seconds.
POWER has two rentable assets (capacity 1,209,600 seconds a week):
week 1 one asset all week (50%), week 2 both all week (100%), week 3
one asset for half the week (25%), week 4 nothing confirmed (0%).
LIFT has two rentable assets, one never booked and one booked for the
single clipped day at the window start. EMPTY has no assets at all.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
)
from kitward import asset_utilization_trend as trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
WEEK = 604_800


def _book(
    store: Store,
    customer: int,
    asset: int,
    starts_at: str,
    ends_at: str,
    *,
    status: str = "confirmed",
) -> None:
    insert_reservation(
        store,
        customer,
        [(asset, 10_000)],
        starts_at=starts_at,
        ends_at=ends_at,
        status=status,
        quoted_cents=10_000,
    )


def _seed(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", depot, power)
    gen2 = insert_asset(store, "GEN-2", depot, power)
    gen_old = insert_asset(store, "GEN-OLD", depot, power, status="retired")
    lift1 = insert_asset(store, "LIFT-1", depot, lift, status="maintenance")
    lift2 = insert_asset(store, "LIFT-2", depot, lift)
    assert lift1 != lift2
    with store.transaction():
        # POWER week 1: GEN-1 all week, plus an overlapping second line
        # on the same asset (seconds merge, lines count both) and a
        # retired asset's booking that must leave both sides.
        _book(store, customer, gen1, "2026-02-02T00:00:00Z", "2026-02-09T00:00:00Z")
        _book(store, customer, gen1, "2026-02-04T00:00:00Z", "2026-02-06T00:00:00Z")
        _book(store, customer, gen_old, "2026-02-02T00:00:00Z", "2026-02-09T00:00:00Z")
        # POWER week 2: both rentable assets all week.
        _book(store, customer, gen1, "2026-02-09T00:00:00Z", "2026-02-16T00:00:00Z")
        _book(
            store,
            customer,
            gen2,
            "2026-02-09T00:00:00Z",
            "2026-02-16T00:00:00Z",
            status="fulfilled",
        )
        # POWER week 3: GEN-1 for 3.5 days.
        _book(store, customer, gen1, "2026-02-16T00:00:00Z", "2026-02-19T12:00:00Z")
        # POWER week 4: only unheld statuses.
        for status in ("draft", "cancelled", "expired"):
            _book(
                store,
                customer,
                gen1,
                "2026-02-23T00:00:00Z",
                "2026-03-02T00:00:00Z",
                status=status,
            )
        # LIFT-2 straddles the window start: one clipped day inside.
        # A hire ending exactly at the window start touches, not counts.
        _book(store, customer, lift2, "2026-01-30T00:00:00Z", "2026-02-03T00:00:00Z")
        _book(store, customer, lift2, "2026-01-26T00:00:00Z", "2026-02-02T00:00:00Z")


def _category(report: dict, code: str) -> dict:
    return next(row for row in report["categories"] if row["category_code"] == code)


def test_weekly_trend_is_exact(store: Store) -> None:
    _seed(store)
    report = trend.utilization_trend(store, as_of=AS_OF, weeks=4)
    assert report["window_start"] == "2026-02-02T00:00:00Z"
    assert report["window_end"] == "2026-03-02T00:00:00Z"
    assert report["weeks"] == 4

    power = _category(report, "POWER")
    assert power["fleet_size"] == 2
    assert power["excluded_assets"] == 1
    assert [week["booked_seconds"] for week in power["weeks"]] == [
        WEEK,
        2 * WEEK,
        WEEK // 2,
        0,
    ]
    assert [week["capacity_seconds"] for week in power["weeks"]] == [2 * WEEK] * 4
    assert [week["utilization_percent"] for week in power["weeks"]] == [
        50.0,
        100.0,
        25.0,
        0.0,
    ]
    assert [week["delta_percentage_points"] for week in power["weeks"]] == [
        None,
        50.0,
        -75.0,
        -25.0,
    ]
    assert [week["direction"] for week in power["weeks"]] == [None, "up", "down", "down"]
    assert [week["active_assets"] for week in power["weeks"]] == [1, 2, 1, 0]
    assert [week["reservation_lines"] for week in power["weeks"]] == [2, 2, 1, 0]
    assert power["booked_seconds"] == 2_116_800
    assert power["capacity_seconds"] == 4_838_400
    assert power["utilization_percent"] == 43.75
    assert power["first_week_percent"] == 50.0
    assert power["last_week_percent"] == 0.0
    assert power["change_percentage_points"] == -50.0
    assert power["direction"] == "down"
    assert power["slope_percentage_points_per_week"] == -22.5
    assert power["peak_week_start"] == "2026-02-09T00:00:00Z"
    assert power["trough_week_start"] == "2026-02-23T00:00:00Z"
    assert power["idle_assets"] == 0

    lift = _category(report, "LIFT")
    assert lift["fleet_size"] == 2
    assert [week["booked_seconds"] for week in lift["weeks"]] == [86_400, 0, 0, 0]
    assert lift["weeks"][0]["utilization_percent"] == 7.14
    assert lift["booked_seconds"] == 86_400
    assert lift["utilization_percent"] == 1.79
    assert lift["idle_assets"] == 1

    empty = _category(report, "EMPTY")
    assert empty["fleet_size"] == 0
    assert empty["utilization_percent"] is None
    assert empty["change_percentage_points"] is None
    assert empty["slope_percentage_points_per_week"] is None
    assert empty["peak_week_start"] is None
    assert all(week["utilization_percent"] is None for week in empty["weeks"])

    assert report["totals"] == {
        "fleet_size": 4,
        "booked_seconds": 2_203_200,
        "capacity_seconds": 9_676_800,
        "utilization_percent": 22.77,
        "idle_asset_count": 1,
    }


def test_idle_assets_and_threshold(store: Store) -> None:
    _seed(store)
    report = trend.utilization_trend(store, as_of=AS_OF, weeks=4)
    assert report["idle_assets"] == [
        {
            "asset_code": "LIFT-1",
            "asset_name": "Asset LIFT-1",
            "category_code": "LIFT",
            "depot_code": "NORTH",
            "status": "maintenance",
            "booked_seconds": 0,
            "window_seconds": 4 * WEEK,
            "utilization_percent": 0.0,
            "last_booked_end": None,
        }
    ]
    # At a 10 percent threshold LIFT-2 (86,400 of 2,419,200 = 3.57%)
    # joins the list; GEN-2 at 25% does not.
    widened = trend.utilization_trend(store, as_of=AS_OF, weeks=4, idle_threshold_percent=10)
    assert [row["asset_code"] for row in widened["idle_assets"]] == ["LIFT-1", "LIFT-2"]
    lift2 = widened["idle_assets"][1]
    assert lift2["booked_seconds"] == 86_400
    assert lift2["utilization_percent"] == 3.57
    assert lift2["last_booked_end"] == "2026-02-03T00:00:00Z"
    assert widened["totals"]["idle_asset_count"] == 2


def test_category_filter_and_single_week(store: Store) -> None:
    _seed(store)
    report = trend.utilization_trend(store, as_of=AS_OF, weeks=1, category_code="POWER")
    assert [row["category_code"] for row in report["categories"]] == ["POWER"]
    power = report["categories"][0]
    assert power["weeks"][0]["week_start"] == "2026-02-23T00:00:00Z"
    assert power["utilization_percent"] == 0.0
    assert power["change_percentage_points"] == 0.0
    assert power["direction"] == "flat"
    assert power["slope_percentage_points_per_week"] == 0.0
    assert {row["asset_code"] for row in report["idle_assets"]} == {"GEN-1", "GEN-2"}
    with pytest.raises(NotFoundError) as caught:
        trend.utilization_trend(store, as_of=AS_OF, category_code="NOPE")
    assert caught.value.code == "category_not_found"


def test_offset_anchor_and_read_only(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    by_offset = trend.utilization_trend(store, as_of="2026-03-04T14:00:00+02:00", weeks=4)
    by_utc = trend.utilization_trend(store, as_of=AS_OF, weeks=4)
    assert by_offset == by_utc
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert before["n"] == after["n"]


def test_rows_flatten_and_foreign_refusal(store: Store) -> None:
    _seed(store)
    report = trend.utilization_trend(store, as_of=AS_OF, weeks=4, category_code="POWER")
    rows = trend.utilization_trend_rows(report)
    assert len(rows) == 4
    assert rows[1] == {
        "category_code": "POWER",
        "week_start": "2026-02-09T00:00:00Z",
        "week_end": "2026-02-16T00:00:00Z",
        "booked_seconds": 2 * WEEK,
        "capacity_seconds": 2 * WEEK,
        "utilization_percent": 100.0,
        "delta_percentage_points": 50.0,
        "direction": "up",
        "active_assets": 2,
        "reservation_lines": 2,
    }
    for foreign in ({}, {"categories": "no"}, {"categories": [{"category_code": "X"}]}):
        with pytest.raises(ValidationError) as caught:
            trend.utilization_trend_rows(foreign)
        assert caught.value.code == "bad_report"


def test_empty_store(store: Store) -> None:
    report = trend.utilization_trend(store, as_of=AS_OF, weeks=2)
    assert report["categories"] == []
    assert report["idle_assets"] == []
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"]["fleet_size"] == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"weeks": 0},
        {"weeks": 53},
        {"weeks": True},
        {"idle_threshold_percent": -1},
        {"idle_threshold_percent": 101},
        {"as_of": datetime(2026, 3, 4, 12, 0)},
        {"as_of": AS_OF + timedelta(microseconds=1)},
        {"as_of": "2026-03-04T12:00:00.500Z"},
        {"as_of": "not-a-time"},
        {"category_code": "bad code!"},
    ],
)
def test_validation_refusals(store: Store, kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        trend.utilization_trend(store, **kwargs)
