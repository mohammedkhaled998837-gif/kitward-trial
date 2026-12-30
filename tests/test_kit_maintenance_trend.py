"""Kit maintenance trend over calendar months, exact."""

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
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_maintenance_trend import (
    kit_maintenance_trend,
    kit_maintenance_trend_report,
    kit_maintenance_trend_rows,
)
from kitward.store import Store

UTC = timezone.utc
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
GEN_DONE = (0, 0, 1, 1, 2, 2)
SAW_DONE = (2, 2, 1, 1, 0, 0)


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
    """KIT-A is GEN-1 + DRILL-1; KIT-B is SAW-1 + DRILL-1.

    Two generator orders a month done on the rising pattern and two
    saw orders on the mirror, 100.00 done and 30.00 cancelled, plus
    one shared drill order done at 50.00 every month, so each kit
    trends on its own asset plus the drill. One generator order is
    still open past its booked end at 1 July, and one un-kitted
    asset order sits outside every figure.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", north, power)
    saw = insert_asset(store, "SAW-1", south, power)
    idle = insert_asset(store, "IDLE-1", north, power)
    insert_kit(store, "KIT-A", [gen, drill])
    insert_kit(store, "KIT-B", [saw, drill])
    insert_kit(store, "KIT-EMPTY", [])
    for month in range(1, 7):
        for asset, done_count in ((gen, GEN_DONE[month - 1]), (saw, SAW_DONE[month - 1])):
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
        insert_maintenance_order(
            store,
            drill,
            f"2026-{month:02d}-15T00:00:00Z",
            "done",
            5000,
            ends_at=f"2026-{month:02d}-16T00:00:00Z",
        )
    insert_maintenance_order(
        store, gen, "2026-06-20T00:00:00Z", "scheduled", 4000, ends_at="2026-06-22T00:00:00Z"
    )
    insert_maintenance_order(
        store, idle, "2026-01-05T00:00:00Z", "done", 99999, ends_at="2026-01-06T00:00:00Z"
    )
    store.connection.commit()


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["kit_code"]: entry for entry in report["kits"]}


def test_worsening_and_improving_kits_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = kit_maintenance_trend_report(store, START, END)
    assert audit_count(store) == before
    entries = by_code(report)
    kit_a, kit_b, empty = entries["KIT-A"], entries["KIT-B"], entries["KIT-EMPTY"]

    assert [m["done_cost_cents"] for m in kit_a["months"]] == [
        5000,
        5000,
        15000,
        15000,
        25000,
        25000,
    ]
    assert kit_a["orders"] == 19 and kit_a["done"] == 12 and kit_a["cancelled"] == 6
    assert kit_a["scheduled"] == 1 and kit_a["open_orders"] == 1 and kit_a["resolved"] == 18
    assert kit_a["completion_rate_percent"] == 66.67
    assert kit_a["cancellation_rate_percent"] == 33.33
    assert kit_a["done_cost_cents"] == 90000 and kit_a["average_done_cost_cents"] == 7500.0
    assert kit_a["open_cost_cents"] == 4000 and kit_a["cancelled_cost_cents"] == 18000
    assert kit_a["share_of_done_cost_percent"] == 50.0 and kit_a["rank"] == 1
    assert kit_a["cost_per_component_cents"] == 45000.0
    assert kit_a["components"] == 2 and kit_a["component_codes"] == ["DRILL-1", "GEN-1"]
    assert kit_a["downtime_seconds"] == 6 * 86400 + 7 * 2 * 86400
    assert kit_a["max_downtime_seconds"] == 2 * 86400
    assert kit_a["assets"] == 2 and kit_a["kinds"] == 1
    assert kit_a["open_overdue"] == 1 and kit_a["open_overdue_max_seconds"] == 9 * 86400
    assert kit_a["mean_monthly_done_cost_cents"] == 15000.0
    assert kit_a["slope_cents_per_month"] == 4571.43
    assert kit_a["intercept_cents"] == 3571.43
    assert kit_a["slope_percent_of_mean"] == 30.48
    assert kit_a["direction"] == "strong_worsening"
    assert kit_a["first_half_mean_done_cost_cents"] == 8333.33
    assert kit_a["second_half_mean_done_cost_cents"] == 21666.67
    assert kit_a["half_change_cents"] == 13333.33 and kit_a["half_change_percent"] == 160.0
    assert kit_a["recent_momentum_cents"] == 13333.33
    assert kit_a["peak_month"] == "2026-05" and kit_a["peak_done_cost_cents"] == 25000
    assert kit_a["trough_month"] == "2026-01" and kit_a["trough_done_cost_cents"] == 5000
    assert kit_a["active_months"] == 6 and kit_a["months_with_done"] == 6
    assert kit_a["reasons"] == ["cost_worsening", "high_cancellation", "open_overdue"]

    assert [m["done_cost_cents"] for m in kit_b["months"]] == [
        25000,
        25000,
        15000,
        15000,
        5000,
        5000,
    ]
    assert kit_b["orders"] == 18 and kit_b["done"] == 12 and kit_b["cancelled"] == 6
    assert kit_b["done_cost_cents"] == 90000 and kit_b["open_cost_cents"] == 0
    assert kit_b["slope_cents_per_month"] == -4571.43
    assert kit_b["slope_percent_of_mean"] == -30.48
    assert kit_b["direction"] == "strong_improvement"
    assert kit_b["half_change_cents"] == -13333.33
    assert kit_b["half_change_percent"] == -61.54
    assert kit_b["peak_month"] == "2026-01" and kit_b["trough_month"] == "2026-05"
    assert kit_b["rank"] == 2 and kit_b["open_overdue"] == 0
    assert kit_b["reasons"] == ["cost_improving", "high_cancellation"]

    assert empty["direction"] == "no_orders" and empty["empty"] is True
    assert empty["reasons"] == ["no_orders", "empty"] and empty["rank"] == 3
    assert empty["completion_rate_percent"] is None
    assert empty["cost_per_component_cents"] is None

    totals = report["totals"]
    assert totals["orders"] == 37 and totals["distinct_orders"] == 31
    assert totals["done"] == 24 and totals["cancelled"] == 12
    assert totals["scheduled"] == 1 and totals["resolved"] == 36
    assert totals["completion_rate_percent"] == 66.67
    assert totals["done_cost_cents"] == 180000
    assert totals["distinct_done_cost_cents"] == 150000
    assert totals["open_cost_cents"] == 4000 and totals["cancelled_cost_cents"] == 36000
    assert totals["open_overdue"] == 1 and totals["distinct_open_overdue"] == 1
    assert totals["kits"] == 3 and totals["kits_with_orders"] == 2
    assert totals["empty_kits"] == 1
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_cents_per_month"] == 0.0
    assert totals["fastest_worsening_kit"] == "KIT-A"
    assert totals["highest_cost_kit"] == "KIT-A"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_orders"] == 1
    assert [m["done_cost_cents"] for m in report["months"]] == [30000] * 6
    assert [m["distinct_done_cost_cents"] for m in report["months"]] == [25000] * 6
    assert [m["orders"] for m in report["months"]] == [6, 6, 6, 6, 6, 7]
    assert [m["distinct_orders"] for m in report["months"]] == [5, 5, 5, 5, 5, 6]
    assert all(m["complete"] for m in report["months"])


def test_kit_filter_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    only_b = kit_maintenance_trend_report(store, START, END, kit_code="KIT-B")
    assert [e["kit_code"] for e in only_b["kits"]] == ["KIT-B"]
    assert only_b["kits"][0]["rank"] == 2
    assert only_b["totals"]["orders"] == 37
    assert only_b["totals"]["done_cost_cents"] == 180000
    limited = kit_maintenance_trend_report(store, START, END, limit=1)
    assert [e["kit_code"] for e in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["done_cost_cents"] == 180000

    single = kit_maintenance_trend(store, "KIT-B", START, END)
    assert single["rank"] == 2 and single["fleet_done_cost_cents"] == 180000
    with raises_code(NotFoundError, "kit_not_found"):
        kit_maintenance_trend(store, "NOPE", START, END)

    rows = kit_maintenance_trend_rows(kit_maintenance_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["orders"]) for row in rows) == 37
    assert sum(int(row["done_cost_cents"]) for row in rows) == 180000
    assert rows[0]["kit_code"] == "KIT-A" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        kit_maintenance_trend_rows({"kits": [{"kit_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_maintenance_trend_rows({})


def test_open_overdue_before_window_and_no_done_cost(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_kit(store, "KIT-A", [gen, old])
    # Open since December, booked to end 20 December: overdue at the
    # window end, but its start is outside the cohort months.
    insert_maintenance_order(
        store, gen, "2025-12-18T00:00:00Z", "in_progress", 9000, ends_at="2025-12-20T00:00:00Z"
    )
    # Two ordered months, nothing finished: no done cost to trend.
    insert_maintenance_order(
        store, gen, "2026-01-10T00:00:00Z", "cancelled", 3000, ends_at="2026-01-12T00:00:00Z"
    )
    insert_maintenance_order(
        store, gen, "2026-02-10T00:00:00Z", "scheduled", 5000, ends_at="2026-02-25T00:00:00Z"
    )
    store.connection.commit()
    report = kit_maintenance_trend_report(store, START, "2026-03-01T00:00:00Z")
    entry = by_code(report)["KIT-A"]
    assert entry["orders"] == 2 and entry["done"] == 0
    assert entry["direction"] == "no_done_cost"
    assert entry["slope_cents_per_month"] == 0.0
    assert entry["slope_percent_of_mean"] is None
    assert entry["peak_month"] is None and entry["average_done_cost_cents"] is None
    # The February order runs fifteen days: severe downtime, and both
    # open orders are overdue at 1 March (71 and 4 days).
    assert entry["max_downtime_seconds"] == 15 * 86400
    assert entry["open_overdue"] == 2
    assert entry["open_overdue_max_seconds"] == 71 * 86400
    assert entry["unrentable_components"] == 1
    assert entry["reasons"] == [
        "no_done_cost",
        "severe_downtime",
        "open_overdue",
        "unrentable_component",
    ]
    assert report["totals"]["highest_cost_kit"] is None
    assert report["totals"]["distinct_open_overdue"] == 2


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = kit_maintenance_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [m["label"] for m in report["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in report["months"]] == [False, True, False]
    # Late-January drill, February all, early-March starts.
    assert report["totals"]["distinct_orders"] == 10
    assert report["totals"]["distinct_done_cost_cents"] == 50000
    offset = kit_maintenance_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = kit_maintenance_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = kit_maintenance_trend_report(store, START, END)
    assert report["kits"] == []
    assert report["totals"]["orders"] == 0
    assert report["totals"]["distinct_orders"] == 0
    assert report["totals"]["completion_rate_percent"] is None
    assert report["totals"]["fastest_worsening_kit"] is None
    assert report["totals"]["highest_cost_kit"] is None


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
        kit_maintenance_trend_report(store, starts, ends)


def test_validation_filters_and_limit(store: Store) -> None:
    seed_world(store)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_maintenance_trend_report(store, START, END, kit_code="NOPE")
    for limit in (0, -1, True):
        with raises_code(ValidationError, "bad_int"):
            kit_maintenance_trend_report(store, START, END, limit=limit)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        kit_maintenance_trend_report(store, START, END, limit=10**5000)
