"""Kit maintenance trend over calendar months, exact."""

from __future__ import annotations

from datetime import timezone
from typing import Any

import pytest

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    OffsetlessTz,
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_trend_filter_limit_refusals,
    assert_trend_rows_refuse_foreign,
    entry_codes,
    maintenance_span,
    raises_code,
    read_only,
    seed_trend_registry,
    trend_bad_windows,
    trend_world,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_maintenance_trend import (
    kit_maintenance_trend,
    kit_maintenance_trend_report,
    kit_maintenance_trend_rows,
)
from kitward.store import Store

UTC = timezone.utc
GEN_DONE = (0, 0, 1, 1, 2, 2)
SAW_DONE = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    """KIT-A is GEN-1 + DRILL-1; KIT-B is SAW-1 + DRILL-1.

    Two generator orders a month done on the rising pattern and two
    saw orders on the mirror, 100.00 done and 30.00 cancelled, plus
    one shared drill order done at 50.00 every month, so each kit
    trends on its own asset plus the drill. One generator order is
    still open past its booked end at 1 July, and one un-kitted
    asset order sits outside every figure.
    """
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER",),
        (),
        (
            ("GEN-1", "NORTH", "POWER"),
            ("DRILL-1", "NORTH", "POWER"),
            ("SAW-1", "SOUTH", "POWER"),
            ("IDLE-1", "NORTH", "POWER"),
        ),
        (("KIT-A", ("GEN-1", "DRILL-1")), ("KIT-B", ("SAW-1", "DRILL-1")), ("KIT-EMPTY", ())),
    )
    _north, _power, gen, drill, saw, idle = (
        ids["NORTH"],
        ids["POWER"],
        ids["GEN-1"],
        ids["DRILL-1"],
        ids["SAW-1"],
        ids["IDLE-1"],
    )
    for month in range(1, 7):
        for asset, done_count in ((gen, GEN_DONE[month - 1]), (saw, SAW_DONE[month - 1])):
            for index in range(2):
                done = index < done_count
                maintenance_span(
                    store,
                    asset,
                    f"2026-{month:02d}-10T00:00:00Z",
                    f"2026-{month:02d}-12T00:00:00Z",
                    "done" if done else "cancelled",
                    10000 if done else 3000,
                )
        maintenance_span(
            store,
            drill,
            f"2026-{month:02d}-15T00:00:00Z",
            f"2026-{month:02d}-16T00:00:00Z",
            "done",
            5000,
        )
    maintenance_span(store, gen, "2026-06-20T00:00:00Z", "2026-06-22T00:00:00Z", "scheduled", 4000)
    maintenance_span(store, idle, "2026-01-05T00:00:00Z", "2026-01-06T00:00:00Z", "done", 99999)
    store.connection.commit()


world = trend_world(seed_world)


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["kit_code"]: entry for entry in report["kits"]}


def test_worsening_and_improving_kits_exact(world: Store) -> None:
    with read_only(world):
        report = kit_maintenance_trend_report(world, START, END)
    entries = by_code(report)
    kit_a, kit_b, empty = entries["KIT-A"], entries["KIT-B"], entries["KIT-EMPTY"]

    assert_month_fields(kit_a["months"], done_cost_cents=[5000, 5000, 15000, 15000, 25000, 25000])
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

    assert_month_fields(kit_b["months"], done_cost_cents=[25000, 25000, 15000, 15000, 5000, 5000])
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
    assert_count_values(
        totals, "direction_counts", strong_worsening=1, strong_improvement=1, no_orders=1
    )
    assert [m["done_cost_cents"] for m in report["months"]] == [30000] * 6
    assert [m["distinct_done_cost_cents"] for m in report["months"]] == [25000] * 6
    assert [m["orders"] for m in report["months"]] == [6, 6, 6, 6, 6, 7]
    assert [m["distinct_orders"] for m in report["months"]] == [5, 5, 5, 5, 5, 6]
    assert all(m["complete"] for m in report["months"])


def test_kit_filter_limit_single_and_rows(world: Store) -> None:
    only_b = kit_maintenance_trend_report(world, START, END, kit_code="KIT-B")
    assert entry_codes(only_b, "kits", "kit_code") == ["KIT-B"]
    assert only_b["kits"][0]["rank"] == 2
    assert only_b["totals"]["orders"] == 37
    assert only_b["totals"]["done_cost_cents"] == 180000
    limited = kit_maintenance_trend_report(world, START, END, limit=1)
    assert entry_codes(limited, "kits", "kit_code") == ["KIT-A"]
    assert limited["totals"]["done_cost_cents"] == 180000

    single = kit_maintenance_trend(world, "KIT-B", START, END)
    assert single["rank"] == 2 and single["fleet_done_cost_cents"] == 180000
    with raises_code(NotFoundError, "kit_not_found"):
        kit_maintenance_trend(world, "NOPE", START, END)

    rows = kit_maintenance_trend_rows(kit_maintenance_trend_report(world, START, END))
    assert len(rows) == 18
    assert_rows_sum(rows, "orders", 37)
    assert_rows_sum(rows, "done_cost_cents", 180000)
    assert rows[0]["kit_code"] == "KIT-A" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(kit_maintenance_trend_rows, "kits", "kit_code", "X")


def test_open_overdue_before_window_and_no_done_cost(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        (),
        (("GEN-1", "NORTH", "POWER"), ("OLD-1", "NORTH", "POWER", "retired")),
        (("KIT-A", ("GEN-1", "OLD-1")),),
    )
    gen = ids["GEN-1"]
    # Open since December, booked to end 20 December: overdue at the
    # window end, but its start is outside the cohort months.
    maintenance_span(
        store, gen, "2025-12-18T00:00:00Z", "2025-12-20T00:00:00Z", "in_progress", 9000
    )
    # Two ordered months, nothing finished: no done cost to trend.
    maintenance_span(store, gen, "2026-01-10T00:00:00Z", "2026-01-12T00:00:00Z", "cancelled", 3000)
    maintenance_span(store, gen, "2026-02-10T00:00:00Z", "2026-02-25T00:00:00Z", "scheduled", 5000)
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
    assert_fields(
        entry, reasons=["no_done_cost", "severe_downtime", "open_overdue", "unrentable_component"]
    )
    assert report["totals"]["highest_cost_kit"] is None
    assert report["totals"]["distinct_open_overdue"] == 2


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    # Late-January drill, February all, early-March starts.
    assert_partial_offset_totals(
        kit_maintenance_trend_report,
        world,
        START,
        END,
        distinct_orders=10,
        distinct_done_cost_cents=50000,
    )


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        kit_maintenance_trend_report,
        store,
        START,
        END,
        "kits",
        orders=0,
        distinct_orders=0,
        completion_rate_percent=None,
        fastest_worsening_kit=None,
        highest_cost_kit=None,
    )


@pytest.mark.parametrize("starts,ends,code", trend_bad_windows(START, END, OffsetlessTz()))
def test_validation(store: Store, starts: Any, ends: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        kit_maintenance_trend_report(store, starts, ends)


def test_validation_filters_and_limit(world: Store) -> None:
    assert_trend_filter_limit_refusals(kit_maintenance_trend_report, world, START, END, "kit")
