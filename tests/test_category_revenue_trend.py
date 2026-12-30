"""Category revenue trend: exact monthly figures and reconciliation."""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
)
from kitward.category_revenue_trend import (
    category_revenue_trend,
    category_revenue_trend_report,
    category_revenue_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-05-01T00:00:00Z"


def seed_world(store: Store) -> None:
    """Jan-Apr 2026: POWER and TOOLS split one hire, then diverge.

    Rental 1 (GEN-1 POWER at NORTH + DRILL-1 TOOLS at SOUTH) bills
    30,001 in January and a -1,001 damage credit in February, so the
    remainder cent lands on GEN-1 by depot-then-asset order. Rental 2
    (DRILL-1) bills TOOLS 20,000 in February and 10,000 in March;
    rental 3 (GEN-1) bills POWER 5,000 in March; rental 4 has no lines
    and bills 777 unattributed in February. Charges in December and
    May sit outside the window. EMPTY holds no assets.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tools = insert_category(store, "TOOLS")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", south, tools)
    insert_asset(store, "SAW-1", south, tools)
    insert_returned_rental(
        store,
        1,
        customer,
        [gen, drill],
        checked_out_at="2026-01-05T09:00:00Z",
        due_at="2026-01-07T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        2,
        customer,
        [drill],
        checked_out_at="2026-02-03T09:00:00Z",
        due_at="2026-02-05T09:00:00Z",
        deposit_held_cents=20000,
    )
    insert_returned_rental(
        store,
        3,
        customer,
        [gen],
        checked_out_at="2026-03-03T09:00:00Z",
        due_at="2026-03-04T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        4,
        customer,
        [],
        checked_out_at="2026-02-10T09:00:00Z",
        due_at="2026-02-11T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 1, "rental", 30001, "2026-01-05T09:00:00Z")
    insert_charge(store, 1, "damage", -1001, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "rental", 20000, "2026-02-03T09:00:00Z")
    insert_charge(store, 2, "rental", 10000, "2026-03-03T09:00:00Z")
    insert_charge(store, 3, "rental", 5000, "2026-03-03T10:00:00Z")
    insert_charge(store, 4, "other", 777, "2026-02-10T09:00:00Z")
    insert_charge(store, 1, "rental", 99999, "2025-12-31T09:00:00Z")
    insert_charge(store, 1, "rental", 88888, "2026-05-01T00:00:00Z")


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["category_code"]: entry for entry in report["categories"]}


def test_exact_trend_and_reconciliation(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = category_revenue_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert [entry["category_code"] for entry in report["categories"]] == [
        "TOOLS",
        "POWER",
        "unattributed",
        "EMPTY",
    ]
    entries = by_code(report)

    tools = entries["TOOLS"]
    assert tools["rank"] == 1 and tools["asset_count"] == 2
    assert [m["net_cents"] for m in tools["months"]] == [15000, 19500, 10000, 0]
    assert tools["gross_revenue_cents"] == 45000
    assert tools["credits_cents"] == 500
    assert tools["net_cents"] == 44500
    assert tools["core_cents"] == 45000 and tools["friction_cents"] == -500
    assert tools["rental_cents"] == 45000 and tools["damage_cents"] == -500
    assert tools["charge_count"] == 4 and tools["rental_count"] == 2
    assert tools["net_share_percent"] == 68.7
    assert tools["net_per_asset_cents"] == 22250.0
    assert tools["credit_rate_percent"] == 1.11
    assert tools["mean_monthly_net_cents"] == 11125.0
    assert tools["slope_cents_per_month"] == -5450.0
    assert tools["direction"] == "declining"
    assert tools["first_half_net_cents"] == 34500
    assert tools["second_half_net_cents"] == 10000
    assert tools["momentum_cents"] == -24500
    assert tools["momentum_percent"] == -71.01
    assert tools["first_half_share_percent"] == 69.31
    assert tools["second_half_share_percent"] == 66.67
    assert tools["share_change_points"] == -2.64
    assert tools["volatility_cents"] == 7248.92
    assert tools["coefficient_of_variation_percent"] == 65.16
    assert tools["peak_month"] == "2026-02" and tools["peak_net_cents"] == 19500
    assert tools["trough_month"] == "2026-04" and tools["trough_net_cents"] == 0
    assert tools["active_month_count"] == 3
    assert tools["reasons"] == ["declining", "volatile"]

    power = entries["POWER"]
    assert power["rank"] == 2 and power["asset_count"] == 1
    # Remainder cents: January 15,001 to POWER, February -501.
    assert [m["net_cents"] for m in power["months"]] == [15001, -501, 5000, 0]
    assert power["gross_revenue_cents"] == 20001
    assert power["credits_cents"] == 501
    assert power["net_cents"] == 19500
    assert power["net_share_percent"] == 30.1
    assert power["net_per_asset_cents"] == 19500.0
    assert power["credit_rate_percent"] == 2.5
    assert power["slope_cents_per_month"] == -3950.2
    assert power["direction"] == "declining"
    assert power["momentum_cents"] == -9500
    assert power["momentum_percent"] == -65.52
    assert power["first_half_share_percent"] == 29.13
    assert power["second_half_share_percent"] == 33.33
    assert power["share_change_points"] == 4.2
    assert power["volatility_cents"] == 6229.34
    assert power["coefficient_of_variation_percent"] == 127.78
    assert power["peak_month"] == "2026-01" and power["peak_net_cents"] == 15001
    assert power["trough_month"] == "2026-02" and power["trough_net_cents"] == -501
    assert power["reasons"] == ["declining", "volatile"]
    february = power["months"][1]
    assert february["gross_revenue_cents"] == 0
    assert february["credits_cents"] == 501
    assert february["cumulative_net_cents"] == 14500
    assert february["change_cents"] == -15502
    assert february["change_percent"] == -103.34
    assert february["share_of_fleet_net_percent"] == -2.53
    assert february["credit_rate_percent"] is None
    assert february["friction_share_percent"] is None
    assert february["charge_count"] == 1 and february["rental_count"] == 1

    unattributed = entries["unattributed"]
    assert unattributed["net_cents"] == 777
    assert unattributed["asset_count"] == 0
    assert unattributed["net_per_asset_cents"] is None
    assert unattributed["direction"] == "insufficient_data"
    assert unattributed["reasons"] == ["volatile"]

    empty = entries["EMPTY"]
    assert empty["net_cents"] == 0 and empty["charge_count"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None and empty["trough_month"] is None
    assert empty["reasons"] == ["no_revenue", "empty_category"]

    fleet = report["fleet_months"]
    assert [m["net_cents"] for m in fleet] == [30001, 19776, 15000, 0]
    assert [m["cumulative_net_cents"] for m in fleet] == [30001, 49777, 64777, 64777]
    assert fleet[1]["change_cents"] == -10225
    assert fleet[1]["change_percent"] == -34.08
    assert [m["active_category_count"] for m in fleet] == [2, 2, 2, 0]
    assert all(m["complete"] for m in fleet)
    # Category months reconcile to fleet months cent-for-cent.
    for index, fleet_month in enumerate(fleet):
        assert (
            sum(e["months"][index]["net_cents"] for e in entries.values())
            == (fleet_month["net_cents"])
        )

    totals = report["totals"]
    assert totals["category_count"] == 3 and totals["entry_count"] == 4
    assert totals["active_category_count"] == 2 and totals["month_count"] == 4
    assert totals["gross_revenue_cents"] == 65778
    assert totals["credits_cents"] == 1001
    assert totals["net_cents"] == 64777
    assert totals["core_cents"] == 65001
    assert totals["friction_cents"] == -1001
    assert totals["other_cents"] == 777
    assert totals["rental_cents"] == 65001 and totals["damage_cents"] == -1001
    assert totals["charge_count"] == 6
    assert totals["unattributed_net_cents"] == 777
    assert totals["direction_counts"] == {
        "improving": 0,
        "stable": 0,
        "declining": 2,
        "insufficient_data": 2,
    }
    assert totals["top_category"] == "TOOLS"
    assert report["truncated"] is False


def test_limit_filter_single_and_rows(store: Store) -> None:
    seed_world(store)
    limited = category_revenue_trend_report(store, START, END, limit=2)
    assert [e["category_code"] for e in limited["categories"]] == ["TOOLS", "POWER"]
    assert limited["truncated"] is True
    assert limited["totals"]["net_cents"] == 64777  # totals cover all

    filtered = category_revenue_trend_report(store, START, END, category_code="POWER")
    assert [e["category_code"] for e in filtered["categories"]] == ["POWER"]
    assert filtered["categories"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["net_cents"] == 64777

    single = category_revenue_trend(store, "unattributed", START, END)
    assert single["category"]["category_code"] == "unattributed"
    assert single["category"]["rank"] == 3
    assert single["totals"]["top_category"] == "TOOLS"

    rows = category_revenue_trend_rows(category_revenue_trend_report(store, START, END))
    assert len(rows) == 16  # four entries, four months each
    power_feb = next(r for r in rows if r["category_code"] == "POWER" and r["month"] == "2026-02")
    assert power_feb["net_cents"] == -501 and power_feb["rank"] == 2
    assert power_feb["direction"] == "declining"

    with raises_code(NotFoundError, "category_not_found"):
        category_revenue_trend_report(store, START, END, category_code="NOPE")
    with raises_code(ValidationError, "bad_report"):
        category_revenue_trend_rows({"categories": [{"category_code": "POWER"}]})
    with raises_code(ValidationError, "bad_report"):
        category_revenue_trend_rows({})


def test_partial_months_offset_and_empty_store(store: Store) -> None:
    empty = category_revenue_trend_report(store, START, END)
    assert empty["categories"] == [] and empty["totals"]["net_cents"] == 0
    assert empty["totals"]["top_category"] is None
    assert [m["net_cents"] for m in empty["fleet_months"]] == [0, 0, 0, 0]

    seed_world(store)
    partial = category_revenue_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [m["month"] for m in partial["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in partial["months"]] == [False, True, False]
    # January's charge predates the window; February and early March stay.
    assert partial["totals"]["net_cents"] == 19776 + 15000

    offset = category_revenue_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["starts_at"] == START and offset["ends_at"] == END
    assert offset["totals"]["net_cents"] == 64777


def test_validation_matrix(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_window"):
        category_revenue_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        category_revenue_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        category_revenue_trend_report(store, "2026-01-01T00:00:00Z", "2037-01-01T00:00:00Z")
    with raises_code(ValidationError, "bad_time"):
        category_revenue_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        category_revenue_trend_report(store, datetime(2026, 1, 1), END)

    class _NoOffset(tzinfo):
        def utcoffset(self, dt: datetime | None) -> None:
            return None

        def tzname(self, dt: datetime | None) -> str:
            return "none"

        def dst(self, dt: datetime | None) -> None:
            return None

    with raises_code(ValidationError, "bad_time"):
        category_revenue_trend_report(store, datetime(2026, 1, 1, tzinfo=_NoOffset()), END)
    for bad_limit in (0, -1, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            category_revenue_trend_report(store, START, END, limit=bad_limit)
    with raises_code(ValidationError, "bad_int"):
        category_revenue_trend_report(store, START, END, limit=10**5000)
    with pytest.raises(ValidationError):
        category_revenue_trend_report(store, START, END, category_code="")
