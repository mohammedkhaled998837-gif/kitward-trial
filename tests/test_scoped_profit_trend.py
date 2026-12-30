"""Category and depot profit trend: exact monthly profit, trend and ranking.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    OffsetlessTz,
    assert_direction_counts,
    assert_month_fields,
    audit_count,
    insert_asset,
    insert_categories,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_depots,
    insert_maintenance_order,
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward.category_profit_trend import (
    category_profit_trend,
    category_profit_trend_report,
    category_profit_trend_rows,
)
from kitward.depot_profit_trend import (
    depot_profit_trend,
    depot_profit_trend_report,
    depot_profit_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from trend_seeders import (
    assert_trend_limited,
    assert_trend_single,
    assert_trend_unknown,
    trend_scopes,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END_BY_SCOPE = {
    "category": datetime(2026, 4, 1, tzinfo=timezone.utc),
    "depot": datetime(2026, 5, 1, tzinfo=timezone.utc),
}

SCOPES = trend_scopes(
    (category_profit_trend_report, category_profit_trend, category_profit_trend_rows),
    (depot_profit_trend_report, depot_profit_trend, depot_profit_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def _by_code(report: dict[str, Any], scope: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row[scope["code"]]: row for row in report[scope["entries"]]}


@pytest.fixture()
def world(store: Store, scope: dict[str, Any], request: pytest.FixtureRequest) -> Store:
    # The category partial-months case seeds its own bare store, as the
    # single-scope suite did; the depot case reads the seeded world.
    if scope["name"] == "category" and "partial" in request.node.name:
        return store
    north, south = insert_depots(store, "NORTH", "SOUTH")
    if scope["name"] == "category":
        power, tool = insert_categories(store, "POWER", "TOOL")
        insert_category(store, "EMPTY")
    else:
        insert_depot(store, "EAST", active=0)
        power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    if scope["name"] == "category":
        # Replacement values are exact multiples of a 10-year daily charge:
        # GEN-1 1,000/day and DRILL-1 200/day, in service from 2026-01-01.
        gen = insert_asset(store, "GEN-1", north, power, replacement_cents=3650000)
        drill = insert_asset(store, "DRILL-1", south, tool, replacement_cents=730000)

        # January cross-category hire: 30,001 splits with the remainder
        # cent to the power line by depot then asset code (GEN-1, NORTH).
        insert_returned_rental(
            store,
            1,
            customer,
            [gen, drill],
            checked_out_at="2026-01-05T09:00:00Z",
            due_at="2026-01-09T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_charge(store, 1, "rental", 30001, "2026-01-05T09:00:00Z")
        # February generator hire; March drill hire.
        insert_returned_rental(
            store,
            2,
            customer,
            [gen],
            checked_out_at="2026-02-03T09:00:00Z",
            due_at="2026-02-05T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_charge(store, 2, "rental", 20000, "2026-02-03T09:00:00Z")
        insert_returned_rental(
            store,
            3,
            customer,
            [drill],
            checked_out_at="2026-03-04T09:00:00Z",
            due_at="2026-03-08T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_charge(store, 3, "rental", 31000, "2026-03-04T09:00:00Z")
        insert_charge(store, 3, "rental", 888888, "2026-04-01T00:00:00Z")  # excluded
        # March no-line rental revenue and a write-off: unattributed.
        insert_returned_rental(
            store,
            4,
            customer,
            [],
            checked_out_at="2026-03-10T09:00:00Z",
            due_at="2026-03-11T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 4, "other", 777, "2026-03-10T09:00:00Z")
        insert_payment(store, customer, 1, "writeoff", 2000, "2026-03-20T09:00:00Z")
        insert_payment(store, customer, 1, "deposit", 50000, "2026-01-05T09:00:00Z")

        insert_maintenance_order(
            store, gen, "2026-01-12T09:00:00Z", "done", 7000, ends_at="2026-01-13T09:00:00Z"
        )
        insert_maintenance_order(
            store, drill, "2026-02-12T09:00:00Z", "done", 3000, ends_at="2026-02-13T09:00:00Z"
        )
        insert_maintenance_order(
            store, gen, "2026-02-12T09:00:00Z", "scheduled", 999, ends_at="2026-02-13T09:00:00Z"
        )
    else:
        gen = insert_asset(store, "GEN-1", north, power)
        gen2 = insert_asset(store, "GEN-2", north, power)
        saw = insert_asset(store, "SAW-1", south, power)

        insert_returned_rental(
            store,
            1,
            customer,
            [gen],
            checked_out_at="2026-01-02T09:00:00Z",
            due_at="2026-04-09T09:00:00Z",
            deposit_held_cents=0,
        )
        for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
            insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
        insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
        insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
        insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
        insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

        insert_returned_rental(
            store,
            2,
            customer,
            [saw],
            checked_out_at="2026-01-02T09:00:00Z",
            due_at="2026-04-09T09:00:00Z",
            deposit_held_cents=0,
        )
        for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
            insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

        # Shared hire: NORTH takes the odd cent (earlier depot code).
        insert_returned_rental(
            store,
            3,
            customer,
            [saw, gen2],
            checked_out_at="2026-01-03T09:00:00Z",
            due_at="2026-01-09T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")

        # No lines: unattributed, never guessed onto a depot.
        insert_returned_rental(
            store,
            4,
            customer,
            [],
            checked_out_at="2026-02-02T09:00:00Z",
            due_at="2026-02-09T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
        insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")

        insert_maintenance_order(
            store, gen, "2026-02-10T09:00:00Z", "done", 5000, ends_at="2026-02-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, gen, "2026-03-10T09:00:00Z", "scheduled", 9999, ends_at="2026-03-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, saw, "2026-01-10T09:00:00Z", "done", 10000, ends_at="2026-01-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, saw, "2026-04-10T09:00:00Z", "in_progress", 2000, ends_at="2026-04-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, gen2, "2026-04-10T09:00:00Z", "cancelled", 7777, ends_at="2026-04-11T09:00:00Z"
        )

        # Write-offs name a customer: unattributed. Cash payments never appear.
        insert_payment(store, customer, 1, "writeoff", 3000, "2026-02-15T09:00:00Z")
        insert_payment(store, customer, 1, "payment", 99999, "2026-01-15T09:00:00Z")
        insert_payment(store, customer, 1, "writeoff", 4444, "2025-12-15T09:00:00Z")
    return store


def test_exact_monthly_profit_and_trend(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "depot":
        before = audit_count(world)
    report = scope["report"](world, START, END_BY_SCOPE[scope["name"]])
    if scope["name"] == "category":
        assert report["starts_at"] == "2026-01-01T00:00:00Z"
        assert report["ends_at"] == "2026-04-01T00:00:00Z"
        assert report["life_years"] == 10
        assert [month["month"] for month in report["months"]] == ["2026-01", "2026-02", "2026-03"]
        assert all(month["complete"] for month in report["months"])
        assert [(row["rank"], row[scope["code"]]) for row in report[scope["entries"]]] == [
            (1, "TOOL"),
            (2, "EMPTY"),
            (3, "unattributed"),
            (4, "POWER"),
        ]
    else:
        assert audit_count(world) == before  # read-only
        assert_month_fields(report["months"], month=["2026-01", "2026-02", "2026-03", "2026-04"])
        assert all(s["complete"] for s in report["months"])
        assert [(r["rank"], r[scope["code"]]) for r in report[scope["entries"]]] == [
            (1, "NORTH"),
            (2, "SOUTH"),
            (3, "unattributed"),
            (4, "EAST"),
        ]
    rows = _by_code(report, scope)
    if scope["name"] == "category":
        first = rows["POWER"]
        assert [month["net_revenue_cents"] for month in first["months"]] == [15001, 20000, 0]
        assert [month["maintenance_cents"] for month in first["months"]] == [7000, 0, 0]
        assert [month["depreciation_cents"] for month in first["months"]] == [31000, 28000, 31000]
        assert [month["profit_cents"] for month in first["months"]] == [-22999, -8000, -31000]
        assert_month_fields(first["months"], cumulative_profit_cents=[-22999, -30999, -61999])
        assert [month["change_cents"] for month in first["months"]] == [None, 14999, -23000]
        assert first["net_revenue_cents"] == 35001
        assert first["maintenance_cents"] == 7000
        assert first["depreciation_cents"] == 90000
        assert first["profit_cents"] == -61999
        assert first["margin_percent"] == -177.13
        assert first["band"] == "loss_making"
        assert first["mean_monthly_profit_cents"] == -20666.33
        assert first["slope_cents_per_month"] == -4000.5
        assert first["intercept_cents"] == -16665.83
        assert first["direction"] == "declining"
        assert first["first_half_profit_cents"] == -22999
        assert first["second_half_profit_cents"] == -39000
        assert first["momentum_cents"] == -16001
        assert first["momentum_percent"] == -69.57
        assert first["peak_month"] == "2026-02"
        assert first["peak_profit_cents"] == -8000
        assert first["trough_month"] == "2026-03"
        assert first["trough_profit_cents"] == -31000
        assert first["profitable_month_count"] == 0
        assert first["loss_month_count"] == 3
        assert first["net_share_percent"] == 42.8
        assert first["profit_share_percent"] is None  # fleet profit is negative
        assert first["reasons"] == ["declining", "loss_making", "depreciation_heavy"]

        second = rows["TOOL"]
        assert [month["net_revenue_cents"] for month in second["months"]] == [15000, 0, 31000]
        assert [month["maintenance_cents"] for month in second["months"]] == [0, 3000, 0]
        assert [month["depreciation_cents"] for month in second["months"]] == [6200, 5600, 6200]
        assert [month["profit_cents"] for month in second["months"]] == [8800, -8600, 24800]
        assert second["net_revenue_cents"] == 46000
        assert second["profit_cents"] == 25000
        assert second["margin_percent"] == 54.35
        assert second["band"] == "strong"
        assert second["mean_monthly_profit_cents"] == 8333.33
        assert second["slope_cents_per_month"] == 8000.0
        assert second["intercept_cents"] == 333.33
        assert second["direction"] == "improving"
        assert second["momentum_cents"] == 7400
        assert second["momentum_percent"] == 84.09
        assert second["net_share_percent"] == 56.25
        assert second["reasons"] == ["volatile"]

        empty = rows["EMPTY"]
        assert [month["profit_cents"] for month in empty["months"]] == [0, 0, 0]
        assert empty["direction"] == "insufficient_data"
        assert empty["margin_percent"] is None
        assert empty["band"] == "no_revenue"
        assert empty["reasons"] == ["no_revenue", scope["empty_reason"]]

        unattributed = rows["unattributed"]
        assert [month["net_revenue_cents"] for month in unattributed["months"]] == [0, 0, 777]
        assert [month["writeoff_cents"] for month in unattributed["months"]] == [0, 0, 2000]
        assert [month["profit_cents"] for month in unattributed["months"]] == [0, 0, -1223]
        assert unattributed["direction"] == "insufficient_data"
        assert unattributed["reasons"] == ["loss_making", "writeoffs_unattributed"]
    else:
        first = rows["NORTH"]
        assert [m["net_revenue_cents"] for m in first["months"]] == [15001, 20000, 30000, 40000]
        assert [m["maintenance_cents"] for m in first["months"]] == [0, 5000, 0, 0]
        assert_month_fields(first["months"], operating_profit_cents=[15001, 15000, 30000, 40000])
        assert_month_fields(
            first["months"], cumulative_operating_profit_cents=[15001, 30001, 60001, 100001]
        )
        assert first["gross_revenue_cents"] == 110001
        assert first["credits_cents"] == 5000
        assert first["net_revenue_cents"] == 105001
        assert first["gross_profit_cents"] == 100001
        assert first["operating_profit_cents"] == 100001
        assert first["committed_maintenance_cents"] == 9999  # memo, never subtracted
        assert first["rental_cents"] == 105001
        assert first["damage_cents"] == 0
        assert first["charge_count"] == 7
        assert first["operating_margin_percent"] == 95.24
        assert first["band"] == "strong"
        assert first["direction"] == "improving"
        assert first["slope_cents_per_month"] == 8999.7
        assert first["intercept_cents"] == 11500.7
        assert first["mean_monthly_operating_profit_cents"] == 25000.25
        assert first["first_half_operating_profit_cents"] == 30001
        assert first["second_half_operating_profit_cents"] == 70000
        assert first["momentum_cents"] == 39999
        assert first["momentum_percent"] == 133.33
        assert first["operating_profit_share_percent"] == 50.25
        assert first["first_half_share_percent"] == 30.07
        assert first["second_half_share_percent"] == 70.55
        assert first["share_change_points"] == 40.48
        assert first["peak_month"] == "2026-04"
        assert first["trough_month"] == "2026-02"
        assert first["growth_streak_months"] == 2
        assert first["reasons"] == []
        february = first["months"][1]
        assert february["operating_margin_percent"] == 75.0
        assert february["maintenance_share_percent"] == 25.0
        assert february["credit_rate_percent"] == 20.0
        assert february["share_of_fleet_operating_profit_percent"] == 30.13
        assert february["change_cents"] == -1

        second = rows["SOUTH"]
        assert_month_fields(second["months"], operating_profit_cents=[35000, 30000, 20000, 10000])
        assert second["net_revenue_cents"] == 105000
        assert second["maintenance_cents"] == 10000
        assert second["committed_maintenance_cents"] == 2000
        assert second["operating_profit_cents"] == 95000
        assert second["operating_margin_percent"] == 90.48
        assert second["direction"] == "declining"
        assert second["slope_cents_per_month"] == -8500.0
        assert second["intercept_cents"] == 36500.0
        assert second["momentum_cents"] == -35000
        assert second["momentum_percent"] == -53.85
        assert second["volatility_cents"] == 9601.43
        assert second["coefficient_of_variation_percent"] == 40.43
        assert second["decline_streak_months"] == 3
        assert second["share_change_points"] == -34.91
        assert second["reasons"] == ["declining", "share_falling"]

        stray = rows["unattributed"]
        assert [m["operating_profit_cents"] for m in stray["months"]] == [0, 4777, -777, 0]
        assert stray["net_revenue_cents"] == 7000
        assert stray["writeoff_cents"] == 3000
        assert stray["writeoff_count"] == 1
        assert stray["operating_profit_cents"] == 4000
        assert stray["direction"] == "declining"
        assert stray["slope_cents_per_month"] == -555.4
        assert stray["reasons"] == ["declining", "writeoffs_present", "share_falling", "volatile"]

        east = rows["EAST"]
        assert east["operating_profit_cents"] == 0
        assert east["band"] == "no_revenue"
        assert east["direction"] == "insufficient_data"
        assert east["operating_margin_percent"] is None
        assert east["reasons"] == ["no_revenue", "inactive_depot"]

        fleet = report["fleet_months"]
        assert [m["operating_profit_cents"] for m in fleet] == [50001, 49777, 49223, 50000]
        assert [m[scope["active_count"]] for m in fleet] == [2, 2, 2, 2]
        assert fleet[1]["operating_margin_percent"] == 86.15
        totals = report["totals"]
        assert totals[scope["count"]] == 3
        assert totals["entry_count"] == 4
        assert totals[scope["active_count"]] == 2
        assert totals["gross_revenue_cents"] == 222778
        assert totals["credits_cents"] == 5777
        assert totals["net_revenue_cents"] == 217001
        assert totals["maintenance_cents"] == 15000
        assert totals["committed_maintenance_cents"] == 11999
        assert totals["gross_profit_cents"] == 202001
        assert totals["writeoff_cents"] == 3000
        assert totals["operating_profit_cents"] == 199001
        assert totals["charge_count"] == 13
        assert totals["maintenance_order_count"] == 2
        assert totals["committed_maintenance_order_count"] == 2
        assert totals["writeoff_count"] == 1
        assert totals["rental_cents"] == 217001
        assert totals["unattributed_operating_profit_cents"] == 4000
        assert totals[scope["top"]] == "NORTH"
        assert_direction_counts(totals, improving=1, stable=0, declining=2, insufficient_data=1)
        # Depot rows plus unattributed reconcile to the fleet, every month.
        for index, month in enumerate(fleet):
            assert (
                sum(r["months"][index]["operating_profit_cents"] for r in report[scope["entries"]])
                == month["operating_profit_cents"]
            )


def test_single_filter_limit_and_rows(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        single = scope["trend"](world, "POWER", START, END_BY_SCOPE[scope["name"]])
        assert single["category"]["rank"] == 4
        assert single["category"]["profit_cents"] == -61999
        assert single["totals"]["profit_cents"] == -38222
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "NOPE-1", START, END_BY_SCOPE[scope["name"]])

        filtered = scope["report"](world, START, END_BY_SCOPE[scope["name"]], category_code="TOOL")
        assert [row[scope["code"]] for row in filtered[scope["entries"]]] == ["TOOL"]
        assert filtered[scope["entries"]][0]["rank"] == 1
        assert filtered["totals"]["profit_cents"] == -38222

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END_BY_SCOPE[scope["name"]],
            scope["entries"],
            scope["code"],
            ["TOOL", "EMPTY"],
            limit=2,
            totals={"profit_cents": -38222},
        )

        report = scope["report"](world, START, END_BY_SCOPE[scope["name"]])
        rows = scope["rows"](report)
        assert len(rows) == 12
        assert rows[0][scope["code"]] == "TOOL"
    else:
        assert_trend_limited(
            scope["report"],
            world,
            START,
            END_BY_SCOPE[scope["name"]],
            scope["entries"],
            scope["code"],
            ["NORTH", "SOUTH"],
            limit=2,
            totals={"operating_profit_cents": 199001},
        )

        filtered = scope["report"](world, START, END_BY_SCOPE[scope["name"]], depot_code="SOUTH")
        assert [r[scope["code"]] for r in filtered[scope["entries"]]] == ["SOUTH"]
        assert filtered[scope["entries"]][0]["rank"] == 2  # fleet rank kept
        assert filtered["totals"]["operating_profit_cents"] == 199001

        assert_trend_single(
            scope["trend"],
            world,
            "unattributed",
            START,
            END_BY_SCOPE[scope["name"]],
            "depot",
            scope["code"],
            3,
            totals={"top_depot": "NORTH"},
        )

        rows = scope["rows"](scope["report"](world, START, END_BY_SCOPE[scope["name"]]))
        assert len(rows) == 16
        assert rows[0][scope["code"]] == "NORTH"
    assert rows[0]["month"] == "2026-01"
    if scope["name"] == "category":
        assert rows[0]["profit_cents"] == 8800
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({scope["entries"]: "nope"})
    else:
        assert rows[0]["operating_profit_cents"] == 15001
        assert sum(r["operating_profit_cents"] for r in rows) == 199001
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({scope["entries"]: [{scope["code"]: "NORTH"}]})
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({})


def test_partial_months_are_not_scaled(store: Store, scope: dict[str, Any], world: Store) -> None:
    if scope["name"] == "category":
        depot = insert_depot(store, "NORTH")
        category = insert_category(store, "POWER")
        insert_asset(store, "GEN-1", depot, category, replacement_cents=3650000)
        report = scope["report"](
            store,
            datetime(2026, 1, 15, tzinfo=timezone.utc),
            datetime(2026, 2, 15, tzinfo=timezone.utc),
        )
        assert [month["complete"] for month in report["months"]] == [False, False]
        first = report[scope["entries"]][0]
        # 17 January days then 14 February days at 1,000/day, no revenue.
        assert [month["depreciation_cents"] for month in first["months"]] == [17000, 14000]
        assert [month["profit_cents"] for month in first["months"]] == [-17000, -14000]
        assert first["profit_cents"] == -31000
    else:
        partial = scope["report"](
            world,
            datetime(2026, 1, 15, tzinfo=timezone.utc),
            datetime(2026, 4, 1, tzinfo=timezone.utc),
        )
        assert [s["complete"] for s in partial["months"]] == [False, True, True]
        # January charges/maintenance fall before the window; the shared hire too.
        assert partial["fleet_months"][0]["operating_profit_cents"] == 0
        offset = timezone(timedelta(hours=2))
        shifted = scope["report"](
            world, START.astimezone(offset), END_BY_SCOPE[scope["name"]].astimezone(offset)
        )
        assert (
            shifted["totals"]
            == scope["report"](world, START, END_BY_SCOPE[scope["name"]])["totals"]
        )
        assert shifted["starts_at"] == "2026-01-01T00:00:00Z"
        # ISO text with an offset normalises the same way.
        text = scope["report"](world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00")
        assert text["totals"] == shifted["totals"]


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_fleet_months_and_totals_reconcile(world: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](world, START, END_BY_SCOPE[scope["name"]])
    fleet = report["fleet_months"]
    assert [month["net_revenue_cents"] for month in fleet] == [30001, 20000, 31777]
    assert [month["maintenance_cents"] for month in fleet] == [7000, 3000, 0]
    assert [month["depreciation_cents"] for month in fleet] == [37200, 33600, 37200]
    assert [month["profit_cents"] for month in fleet] == [-14199, -16600, -7423]
    assert [month["cumulative_profit_cents"] for month in fleet] == [-14199, -30799, -38222]
    assert [month[scope["active_count"]] for month in fleet] == [2, 2, 2]

    totals = report["totals"]
    assert totals[scope["count"]] == 3
    assert totals["entry_count"] == 4
    assert totals["month_count"] == 3
    assert totals["net_revenue_cents"] == 81778
    assert totals["maintenance_cents"] == 10000
    assert totals["depreciation_cents"] == 108000
    assert totals["writeoff_cents"] == 2000
    assert totals["direct_cost_cents"] == 120000
    assert totals["profit_cents"] == -38222
    assert totals["margin_percent"] == -46.74
    assert totals["band"] == "loss_making"
    assert totals["capital_cents"] == 4380000
    assert totals["profitable_category_count"] == 1
    assert totals["loss_making_category_count"] == 1
    assert totals["unattributed_profit_cents"] == -1223
    assert_direction_counts(totals, improving=1, stable=0, declining=1, insufficient_data=2)
    assert totals[scope["top"]] == "TOOL"
    for key in ("net_revenue_cents", "maintenance_cents", "depreciation_cents", "profit_cents"):
        assert sum(row[key] for row in report[scope["entries"]]) == totals[key]
        assert sum(month[key] for month in fleet) == totals[key]


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_offset_text_and_read_only(world: Store, scope: dict[str, Any]) -> None:
    before = audit_count(world)
    report = scope["report"](world, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
    assert report["totals"]["profit_cents"] == -38222
    assert audit_count(world) == before


def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, START, END_BY_SCOPE[scope["name"]])
    assert report[scope["entries"]] == []
    if scope["name"] == "category":
        assert [month["profit_cents"] for month in report["fleet_months"]] == [0, 0, 0]
        assert report["totals"]["profit_cents"] == 0
        assert report["totals"]["margin_percent"] is None
    else:
        assert report["totals"]["operating_profit_cents"] == 0
    assert report["totals"][scope["top"]] is None
    if scope["name"] == "depot":
        assert [m["operating_profit_cents"] for m in report["fleet_months"]] == [0, 0, 0, 0]
        with raises_code(NotFoundError, scope["not_found"]):
            scope["report"](store, START, END_BY_SCOPE[scope["name"]], depot_code="unattributed")


def test_validation(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        report = scope["report"]
        with raises_code(ValidationError, "bad_window"):
            report(world, END_BY_SCOPE[scope["name"]], START)
        with raises_code(ValidationError, "bad_window"):
            report(world, START, START)
        with raises_code(ValidationError, "bad_window"):
            report(world, START, START + timedelta(days=3661))
        with raises_code(ValidationError, "bad_time"):
            report(world, "2026-01-01T00:00:00.500Z", END_BY_SCOPE[scope["name"]])
        with raises_code(ValidationError, "bad_time"):
            report(world, datetime(2026, 1, 1), END_BY_SCOPE[scope["name"]])
        with raises_code(ValidationError, "bad_int"):
            report(world, START, END_BY_SCOPE[scope["name"]], limit=0)
        with raises_code(ValidationError, "bad_int"):
            report(world, START, END_BY_SCOPE[scope["name"]], limit=True)
        with raises_code(ValidationError, "bad_int"):
            report(world, START, END_BY_SCOPE[scope["name"]], limit=10**5000)
        with raises_code(ValidationError, "bad_int"):
            report(world, START, END_BY_SCOPE[scope["name"]], life_years=0)
        with raises_code(ValidationError, "bad_int"):
            report(world, START, END_BY_SCOPE[scope["name"]], life_years=51)
        with raises_code(ValidationError, "bad_code"):
            scope["trend"](world, "not a code", START, END_BY_SCOPE[scope["name"]])
    else:
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, END_BY_SCOPE[scope["name"]], START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, START, START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, START, START + timedelta(days=3661))
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, "2026-01-01T00:00:00.500Z", END_BY_SCOPE[scope["name"]])
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, datetime(2026, 1, 1), END_BY_SCOPE[scope["name"]])  # naive
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, 10**5000, END_BY_SCOPE[scope["name"]])  # type: ignore[arg-type]

        with raises_code(ValidationError, "bad_time"):
            scope["report"](
                world, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), END_BY_SCOPE[scope["name"]]
            )
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, START, END_BY_SCOPE[scope["name"]], limit=0)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, START, END_BY_SCOPE[scope["name"]], limit=True)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, START, END_BY_SCOPE[scope["name"]], limit=10**5000)
        assert_trend_unknown(
            world,
            START,
            END_BY_SCOPE[scope["name"]],
            "NOWHERE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=("depot",),
        )


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_writeoff_only_unattributed_row(store: Store, scope: dict[str, Any]) -> None:
    insert_depot(store, "NORTH")
    customer = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store,
        1,
        customer,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_payment(store, customer, 1, "writeoff", 5000, "2026-02-15T09:00:00Z")
    report = scope["report"](store, START, END_BY_SCOPE[scope["name"]])
    rows = _by_code(report, scope)
    assert rows["unattributed"]["operating_profit_cents"] == -5000
    assert rows["unattributed"]["band"] == "no_revenue"
    assert rows["unattributed"]["reasons"] == ["loss_making", "no_revenue", "writeoffs_present"]
    assert report["totals"]["operating_profit_cents"] == -5000
    assert report["totals"][scope["top"]] == "NORTH"
