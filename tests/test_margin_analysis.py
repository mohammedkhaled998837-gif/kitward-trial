"""Margin analysis: exact margins, drivers, segments and target gap."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward import margin_analysis, profit_waterfall
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 4, 1, tzinfo=timezone.utc)


def _rental(store: Store, rental_id: int, customer_id: int, asset_ids: list[int]) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer_id,
        asset_ids,
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")

    # Prior equal window [2025-12-04, 2026-02-01).
    _rental(store, 5, alpha, [gen])
    insert_charge(store, 5, "rental", 50000, "2026-01-15T09:00:00Z")
    insert_charge(store, 5, "damage", -5000, "2026-01-16T09:00:00Z")
    insert_maintenance_order(
        store, gen, "2026-01-10T09:00:00Z", "done", 9000, ends_at="2026-01-11T09:00:00Z"
    )
    insert_payment(store, alpha, 5, "writeoff", 1000, "2026-01-20T09:00:00Z")

    # Current window.
    _rental(store, 1, alpha, [gen])
    insert_charge(store, 1, "rental", 60000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "late", 10000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    _rental(store, 2, beta, [saw])
    insert_charge(store, 2, "rental", 30000, "2026-02-05T09:00:00Z")
    insert_charge(store, 2, "delivery", 2000, "2026-02-05T10:00:00Z")
    insert_charge(store, 2, "delivery", -2000, "2026-02-08T09:00:00Z")
    # Cross-depot/category: 10,001 splits 5,001 NORTH/POWER, 5,000 SOUTH/LIFT.
    _rental(store, 3, alpha, [gen, saw])
    insert_charge(store, 3, "rental", 10001, "2026-03-10T09:00:00Z")
    # No lines: unattributed revenue; write-offs land there too.
    _rental(store, 4, beta, [])
    insert_charge(store, 4, "other", 777, "2026-03-11T09:00:00Z")
    # Outside both windows.
    insert_charge(store, 2, "rental", 888888, "2026-04-01T00:00:00Z")

    insert_maintenance_order(
        store, gen, "2026-02-10T09:00:00Z", "done", 12000, ends_at="2026-02-11T09:00:00Z"
    )
    insert_maintenance_order(
        store, saw, "2026-03-15T09:00:00Z", "done", 3000, ends_at="2026-03-16T09:00:00Z"
    )
    insert_maintenance_order(
        store, gen, "2026-02-20T09:00:00Z", "scheduled", 9999, ends_at="2026-02-21T09:00:00Z"
    )
    insert_payment(store, alpha, 1, "writeoff", 4000, "2026-02-20T09:00:00Z")
    insert_payment(store, beta, 2, "writeoff", 1000, "2026-03-25T09:00:00Z")
    return store


def _by_code(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {str(row[key]): row for row in rows}


def test_margin_exact(world: Store) -> None:
    report = margin_analysis.margin_analysis_report(world, START, END, target_margin_percent=50)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-04-01T00:00:00Z"
    assert report["prior_starts_at"] == "2025-12-04T00:00:00Z"
    assert report["prior_ends_at"] == "2026-02-01T00:00:00Z"
    assert report["window_seconds"] == 59 * 86400
    assert report["band"] == "exceeds_target"
    assert report["flags"] == ["writeoffs_present"]
    totals = report["totals"]
    assert totals["gross_billed_revenue_cents"] == 112778
    assert totals["credits_cents"] == 7000
    assert totals["net_revenue_cents"] == 105778
    assert totals["maintenance_cost_cents"] == 15000
    assert totals["gross_profit_cents"] == 90778
    assert totals["writeoff_cents"] == 5000
    assert totals["operating_profit_cents"] == 85778
    assert totals["direct_cost_cents"] == 20000
    assert totals["credit_rate_percent"] == 6.21
    assert totals["maintenance_percent_of_net_revenue"] == 14.18
    assert totals["writeoff_percent_of_net_revenue"] == 4.73
    assert totals["gross_margin_percent"] == 85.82
    assert totals["operating_margin_percent"] == 81.09
    assert totals["markup_on_direct_cost_percent"] == 428.89
    assert totals["required_operating_profit_cents"] == 52889
    assert totals["margin_gap_cents"] == -32889
    assert totals["margin_gap_points"] == -31.09
    assert totals["target_met"] is True
    assert totals["charge_count"] == 8
    assert totals["maintenance_orders"] == 2
    assert totals["writeoff_count"] == 2
    # Reconciles with the waterfall's operating profit.
    waterfall = profit_waterfall.profit_waterfall(world, START, END)
    assert totals["operating_profit_cents"] == waterfall["totals"]["operating_profit_cents"]


def test_prior_and_driver_bridge(world: Store) -> None:
    report = margin_analysis.margin_analysis_report(world, START, END)
    prior = report["prior_totals"]
    assert prior["gross_billed_revenue_cents"] == 50000
    assert prior["credits_cents"] == 5000
    assert prior["net_revenue_cents"] == 45000
    assert prior["maintenance_cost_cents"] == 9000
    assert prior["writeoff_cents"] == 1000
    assert prior["operating_profit_cents"] == 35000
    assert prior["operating_margin_percent"] == 77.78
    comparison = report["comparison"]
    assert comparison == {
        "gross_revenue_delta_cents": 62778,
        "credits_delta_cents": 2000,
        "credits_impact_cents": -2000,
        "net_revenue_delta_cents": 60778,
        "net_revenue_growth_percent": 135.06,
        "maintenance_delta_cents": 6000,
        "maintenance_impact_cents": -6000,
        "writeoff_delta_cents": 4000,
        "writeoff_impact_cents": -4000,
        "operating_profit_delta_cents": 50778,
        "operating_profit_growth_percent": 145.08,
        "operating_margin_change_points": 3.31,
    }
    # The bridge identity holds to the cent.
    assert (
        comparison["gross_revenue_delta_cents"]
        + comparison["credits_impact_cents"]
        + comparison["maintenance_impact_cents"]
        + comparison["writeoff_impact_cents"]
        == comparison["operating_profit_delta_cents"]
    )


def test_segments_exact_and_reconcile(world: Store) -> None:
    report = margin_analysis.margin_analysis_report(world, START, END)
    categories = _by_code(report["by_category"], "category_code")
    assert [row["category_code"] for row in report["by_category"]] == [
        "LIFT",
        "POWER",
        "unattributed",
    ]
    power, lift, unattributed = categories["POWER"], categories["LIFT"], categories["unattributed"]
    assert (power["rank"], lift["rank"], unattributed["rank"]) == (2, 1, 3)
    assert power["net_revenue_cents"] == 70001
    assert power["maintenance_cost_cents"] == 12000
    assert power["operating_profit_cents"] == 58001
    assert power["operating_margin_percent"] == 82.86
    assert power["prior_operating_profit_cents"] == 36000
    assert power["prior_operating_margin_percent"] == 80.0
    assert power["operating_profit_delta_cents"] == 22001
    assert power["share_of_operating_change_percent"] == 43.33
    assert lift["net_revenue_cents"] == 35000
    assert lift["operating_profit_cents"] == 32000
    assert lift["operating_margin_percent"] == 91.43
    assert lift["operating_profit_delta_cents"] == 32000
    assert lift["share_of_operating_change_percent"] == 63.02
    assert unattributed["net_revenue_cents"] == 777
    assert unattributed["writeoff_cents"] == 5000
    assert unattributed["operating_profit_cents"] == -4223
    assert unattributed["operating_margin_percent"] == -543.5
    assert unattributed["band"] == "loss_making"
    assert unattributed["share_of_operating_change_percent"] == -6.35
    for key in ("net_revenue_cents", "maintenance_cost_cents", "operating_profit_cents"):
        assert sum(row[key] for row in report["by_category"]) == report["totals"][key]
        assert sum(row[key] for row in report["by_depot"]) == report["totals"][key]

    depots = _by_code(report["by_depot"], "depot_code")
    assert [row["depot_code"] for row in report["by_depot"]] == [
        "SOUTH",
        "NORTH",
        "unattributed",
        "EAST",
    ]
    assert depots["NORTH"]["operating_profit_cents"] == 58001
    assert depots["SOUTH"]["operating_profit_cents"] == 32000
    assert depots["EAST"]["net_revenue_cents"] == 0
    assert depots["EAST"]["operating_margin_percent"] is None
    assert depots["EAST"]["band"] == "no_revenue"
    assert depots["EAST"]["active"] is False


def test_months_exact(world: Store) -> None:
    report = margin_analysis.margin_analysis_report(world, START, END)
    february, march = report["by_month"]
    assert february["month"] == "2026-02"
    assert february["net_revenue_cents"] == 95000
    assert february["operating_profit_cents"] == 79000
    assert february["operating_margin_percent"] == 83.16
    assert march["month"] == "2026-03"
    assert march["net_revenue_cents"] == 10778
    assert march["operating_profit_cents"] == 6778
    assert march["operating_margin_percent"] == 62.89
    assert (
        february["operating_profit_cents"] + march["operating_profit_cents"]
        == report["totals"]["operating_profit_cents"]
    )


def test_target_gap_and_sensitivity(world: Store) -> None:
    report = margin_analysis.margin_analysis_report(world, START, END, target_margin_percent=85)
    totals = report["totals"]
    assert report["band"] == "near_target"
    assert totals["required_operating_profit_cents"] == 89912
    assert totals["margin_gap_cents"] == 4134
    assert totals["margin_gap_points"] == 3.91
    assert totals["target_met"] is False
    assert report["flags"] == ["below_target", "writeoffs_present"]
    assert report["sensitivity"] == {
        "required_net_revenue_cents": 133334,
        "additional_net_revenue_needed_cents": 27556,
        "additional_net_revenue_percent_of_gross": 24.43,
        "cost_reduction_needed_cents": 4134,
    }
    # At an entered 50% target the sensitivity needs nothing more.
    default = margin_analysis.margin_analysis_report(world, START, END, target_margin_percent=50)
    assert default["sensitivity"] == {
        "required_net_revenue_cents": 40000,
        "additional_net_revenue_needed_cents": 0,
        "additional_net_revenue_percent_of_gross": 0.0,
        "cost_reduction_needed_cents": 0,
    }
    # No target entered reads as not set, never an invented 50%.
    unset = margin_analysis.margin_analysis_report(world, START, END)
    assert unset["target_margin_percent"] is None
    assert unset["band"] == "target_not_set"
    assert unset["totals"]["target_met"] is None
    assert unset["totals"]["margin_gap_cents"] is None
    assert unset["sensitivity"]["required_net_revenue_cents"] is None
    # A 100% target is unreachable while costs are positive.
    full = margin_analysis.margin_analysis_report(world, START, END, target_margin_percent=100)
    assert full["band"] == "below_target"
    assert full["sensitivity"]["required_net_revenue_cents"] is None
    assert full["sensitivity"]["additional_net_revenue_needed_cents"] is None
    assert full["sensitivity"]["cost_reduction_needed_cents"] == 20000


def test_limit_truncates_segments_not_totals(world: Store) -> None:
    report = margin_analysis.margin_analysis_report(world, START, END, limit=1)
    assert [row["category_code"] for row in report["by_category"]] == ["LIFT"]
    assert [row["depot_code"] for row in report["by_depot"]] == ["SOUTH"]
    assert report["segments_truncated"] is True
    assert report["totals"]["operating_profit_cents"] == 85778
    assert len(report["by_month"]) == 2


def test_category_single_and_rows(world: Store) -> None:
    single = margin_analysis.category_margin(world, "POWER", START, END)
    assert single["rank"] == 2
    assert single["operating_profit_cents"] == 58001
    assert single["fleet_operating_margin_percent"] == 81.09
    assert single["prior_starts_at"] == "2025-12-04T00:00:00Z"
    unattributed = margin_analysis.category_margin(world, "unattributed", START, END)
    assert unattributed["operating_profit_cents"] == -4223
    with raises_code(NotFoundError, "category_not_found"):
        margin_analysis.category_margin(world, "NOPE", START, END)
    report = margin_analysis.margin_analysis_report(world, START, END)
    rows = margin_analysis.margin_rows(report)
    assert [row["category_code"] for row in rows] == ["LIFT", "POWER", "unattributed"]
    assert sum(row["operating_profit_cents"] for row in rows) == 85778
    with raises_code(ValidationError, "bad_report"):
        margin_analysis.margin_rows({"by_category": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        margin_analysis.margin_rows({})


def test_empty_store(store: Store) -> None:
    report = margin_analysis.margin_analysis_report(store, START, END)
    totals = report["totals"]
    assert totals["net_revenue_cents"] == 0
    assert totals["operating_profit_cents"] == 0
    assert totals["operating_margin_percent"] is None
    assert totals["required_operating_profit_cents"] is None
    assert totals["target_met"] is None
    assert report["band"] == "no_revenue"
    assert report["flags"] == ["no_revenue"]
    assert report["comparison"]["net_revenue_growth_percent"] == 0.0
    assert report["comparison"]["operating_margin_change_points"] is None
    # No target entered: Kitward supplies none, so it reads not set.
    assert report["target_margin_percent"] is None
    assert report["sensitivity"]["required_net_revenue_cents"] is None
    assert report["sensitivity"]["additional_net_revenue_needed_cents"] is None
    assert report["sensitivity"]["cost_reduction_needed_cents"] is None
    assert report["by_category"] == []
    assert report["by_depot"] == []
    assert [row["month"] for row in report["by_month"]] == ["2026-02", "2026-03"]


def test_loss_making_and_declining(store: Store) -> None:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    customer = insert_customer(store, "ALPHA")
    _rental(store, 1, customer, [asset])
    insert_charge(store, 1, "rental", 100000, "2026-01-15T09:00:00Z")
    _rental(store, 2, customer, [asset])
    insert_charge(store, 2, "rental", 10000, "2026-02-15T09:00:00Z")
    insert_charge(store, 2, "damage", -2000, "2026-02-16T09:00:00Z")
    insert_maintenance_order(
        store, asset, "2026-02-20T09:00:00Z", "done", 20000, ends_at="2026-02-21T09:00:00Z"
    )
    report = margin_analysis.margin_analysis_report(store, START, END, target_margin_percent=50)
    assert report["totals"]["net_revenue_cents"] == 8000
    assert report["totals"]["operating_profit_cents"] == -12000
    assert report["totals"]["operating_margin_percent"] == -150.0
    assert report["band"] == "loss_making"
    assert report["flags"] == [
        "operating_loss",
        "below_target",
        "credits_high",
        "maintenance_heavy",
        "margin_declining",
        "revenue_declining",
    ]
    assert report["comparison"]["operating_margin_change_points"] == -250.0


def test_read_only_and_offset_equivalence(world: Store) -> None:
    before = audit_count(world)
    plain = margin_analysis.margin_analysis_report(world, START, END)
    offset = margin_analysis.margin_analysis_report(
        world, "2026-02-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00"
    )
    assert offset == plain
    assert audit_count(world) == before


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


def test_validation(world: Store) -> None:
    for target in (-1, 101, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            margin_analysis.margin_analysis_report(world, START, END, target_margin_percent=target)  # type: ignore[arg-type]
    for limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            margin_analysis.margin_analysis_report(world, START, END, limit=limit)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        margin_analysis.margin_analysis_report(world, "2026-02-01T00:00:00.5Z", END)
    with raises_code(ValidationError, "bad_time"):
        margin_analysis.margin_analysis_report(world, datetime(2026, 2, 1), END)
    with raises_code(ValidationError, "bad_time"):
        margin_analysis.margin_analysis_report(
            world, datetime(2026, 2, 1, tzinfo=_OffsetLess()), END
        )
    with raises_code(ValidationError, "bad_window"):
        margin_analysis.margin_analysis_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        margin_analysis.margin_analysis_report(world, START, START)
