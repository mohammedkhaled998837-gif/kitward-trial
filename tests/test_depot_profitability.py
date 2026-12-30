"""Depot profitability: exact walk, wear, capital return and movement."""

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
from kitward import depot_profitability as dp
from kitward import profit_waterfall
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

FEB = ("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST")
    power = insert_category(store, "POWER")
    acme = insert_customer(store, "ACME")
    # Replacement values wear at exact daily rates over a 10-year life:
    # GEN-1 1,000/day, GEN-2 500/day, SAW-1 200/day.
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=3_650_000)
    gen2 = insert_asset(
        store, "GEN-2", north, power, replacement_cents=1_825_000, status="maintenance"
    )
    saw = insert_asset(store, "SAW-1", south, power, replacement_cents=730_000)
    insert_asset(store, "OLD-1", south, power, replacement_cents=100_000, status="retired")
    # Prior window (4 Jan - 1 Feb): one NORTH hire.
    insert_returned_rental(
        store,
        1,
        acme,
        [gen1],
        checked_out_at="2026-01-10T00:00:00Z",
        due_at="2026-01-12T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 1, "rental", 50_000, "2026-01-10T00:00:00Z")
    insert_maintenance_order(
        store, gen1, "2026-01-15T00:00:00Z", "done", 5_000, ends_at="2026-01-16T00:00:00Z"
    )
    # Current window: NORTH hire with a credit, a cross-depot hire
    # whose odd cent lands on NORTH (first line by depot code), and a
    # SOUTH hire.
    insert_returned_rental(
        store,
        2,
        acme,
        [gen1],
        checked_out_at="2026-02-02T00:00:00Z",
        due_at="2026-02-04T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 2, "rental", 60_000, "2026-02-02T00:00:00Z")
    insert_charge(store, 2, "damage", 5_000, "2026-02-04T00:00:00Z")
    insert_charge(store, 2, "other", -5_000, "2026-02-05T00:00:00Z")
    insert_returned_rental(
        store,
        3,
        acme,
        [gen2, saw],
        checked_out_at="2026-02-10T00:00:00Z",
        due_at="2026-02-12T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 3, "rental", 30_001, "2026-02-10T00:00:00Z")
    insert_returned_rental(
        store,
        4,
        acme,
        [saw],
        checked_out_at="2026-02-20T00:00:00Z",
        due_at="2026-02-21T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 4, "rental", 10_000, "2026-02-20T00:00:00Z")
    insert_maintenance_order(
        store, gen1, "2026-02-05T00:00:00Z", "done", 10_000, ends_at="2026-02-06T00:00:00Z"
    )
    insert_maintenance_order(
        store, gen2, "2026-02-06T00:00:00Z", "scheduled", 7_000, ends_at="2026-02-07T00:00:00Z"
    )
    insert_maintenance_order(
        store, saw, "2026-02-07T00:00:00Z", "done", 20_000, ends_at="2026-02-08T00:00:00Z"
    )
    insert_payment(store, acme, 2, "writeoff", 8_000, "2026-02-15T00:00:00Z")


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["depot_code"]: entry for entry in report["depots"]}


def test_exact_walk_wear_and_capital_return(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = dp.depot_profitability_report(store, *FEB)
    assert audit_count(store) == before  # read-only
    assert report["prior_starts_at"] == "2026-01-04T00:00:00Z"
    assert report["band"] == "healthy"
    assert report["flags"] == ["writeoffs_present"]
    depots = by_code(report)
    assert [entry["depot_code"] for entry in report["depots"]] == [
        "NORTH",
        "EAST",
        "SOUTH",
        "unattributed",
    ]

    north = depots["NORTH"]
    assert north["rank"] == 1 and north["band"] == "strong"
    assert north["gross_billed_revenue_cents"] == 80_001
    assert north["credits_cents"] == 5_000
    assert north["net_revenue_cents"] == 75_001
    assert north["share_of_net_revenue_percent"] == 75.0
    assert north["maintenance_cost_cents"] == 10_000
    assert north["committed_maintenance_cents"] == 7_000
    assert north["gross_profit_cents"] == 65_001
    assert north["operating_profit_cents"] == 65_001
    assert north["depreciation_cents"] == 42_000  # 28 days at 1,500/day
    assert north["economic_profit_cents"] == 23_001
    assert north["economic_margin_percent"] == 30.67
    assert north["share_of_economic_profit_percent"] == 159.72
    assert north["fleet_asset_count"] == 2
    assert north["fleet_replacement_cents"] == 5_475_000
    assert north["exposure_asset_days"] == 56.0
    assert north["booked_asset_days"] == 4.0
    assert north["utilization_percent"] == 7.14
    assert north["net_revenue_per_asset_cents"] == 37_500.5
    assert north["economic_profit_per_asset_cents"] == 11_500.5
    assert north["economic_profit_per_booked_day_cents"] == 5_750.25
    assert north["return_on_fleet_capital_percent"] == 0.42
    assert north["annualised_return_percent"] == 5.48
    assert north["break_even_net_revenue_cents"] == 52_000
    assert north["break_even_shortfall_cents"] == 0
    assert north["required_uplift_percent"] == 0.0
    assert north["reasons"] == ["low_utilization"]
    assert north["prior"] == {
        "net_revenue_cents": 50_000,
        "maintenance_cost_cents": 5_000,
        "gross_profit_cents": 45_000,
        "depreciation_cents": 42_000,
        "economic_profit_cents": 3_000,
        "economic_margin_percent": 6.0,
    }
    assert north["net_revenue_change_cents"] == 25_001
    assert north["net_revenue_change_percent"] == 50.0
    assert north["economic_profit_change_cents"] == 20_001
    assert north["margin_change_points"] == 24.67

    south = depots["SOUTH"]
    assert south["rank"] == 3 and south["band"] == "loss_making"
    assert south["net_revenue_cents"] == 25_000
    assert south["gross_profit_cents"] == 5_000
    assert south["depreciation_cents"] == 5_600
    assert south["economic_profit_cents"] == -600
    assert south["economic_margin_percent"] == -2.4
    assert south["excluded_asset_count"] == 1
    assert south["excluded_replacement_cents"] == 100_000
    assert south["booked_asset_days"] == 3.0
    assert south["utilization_percent"] == 10.71
    assert south["economic_profit_per_booked_day_cents"] == -200.0
    assert south["return_on_fleet_capital_percent"] == -0.08
    assert south["break_even_net_revenue_cents"] == 25_600
    assert south["break_even_shortfall_cents"] == 600
    assert south["required_uplift_percent"] == 2.4
    assert south["reasons"] == [
        "economic_loss",
        "maintenance_heavy",
        "wear_exceeds_gross_profit",
        "low_utilization",
    ]
    assert south["prior"]["economic_profit_cents"] == -5_600
    assert south["prior"]["economic_margin_percent"] is None
    assert south["margin_change_points"] is None

    east = depots["EAST"]
    assert east["band"] == "no_revenue" and east["economic_profit_cents"] == 0
    assert east["economic_margin_percent"] is None
    assert east["utilization_percent"] is None
    assert east["reasons"] == []

    unattributed = depots["unattributed"]
    assert unattributed["writeoff_cents"] == 8_000
    assert unattributed["operating_profit_cents"] == -8_000
    assert unattributed["economic_profit_cents"] == -8_000
    assert unattributed["break_even_shortfall_cents"] == 8_000
    assert unattributed["required_uplift_percent"] is None
    assert unattributed["reasons"] == ["economic_loss", "writeoffs_present"]

    totals = report["totals"]
    assert totals["gross_billed_revenue_cents"] == 105_001
    assert totals["credits_cents"] == 5_000
    assert totals["net_revenue_cents"] == 100_001
    assert totals["maintenance_cost_cents"] == 30_000
    assert totals["gross_profit_cents"] == 70_001
    assert totals["operating_profit_cents"] == 62_001
    assert totals["depreciation_cents"] == 47_600
    assert totals["economic_profit_cents"] == 14_401
    assert totals["economic_margin_percent"] == 14.4
    assert totals["fleet_replacement_cents"] == 6_205_000
    assert totals["return_on_fleet_capital_percent"] == 0.23
    assert totals["depot_count"] == 3
    assert totals["profitable_depot_count"] == 1
    assert totals["loss_making_depot_count"] == 1
    assert totals["best_depot_code"] == "NORTH"
    assert totals["worst_depot_code"] == "SOUTH"
    assert totals["prior_net_revenue_cents"] == 50_000
    assert totals["prior_economic_profit_cents"] == -2_600
    assert totals["net_revenue_change_cents"] == 50_001
    assert totals["net_revenue_change_percent"] == 100.0
    assert totals["economic_profit_change_cents"] == 17_001
    # Depot rows reconcile to totals, and the recorded walk matches
    # the profit waterfall cent for cent.
    for field in (
        "net_revenue_cents",
        "gross_profit_cents",
        "operating_profit_cents",
        "economic_profit_cents",
        "depreciation_cents",
    ):
        assert sum(entry[field] for entry in report["depots"]) == totals[field]
    waterfall = profit_waterfall.profit_waterfall(store, *FEB)
    assert waterfall["totals"]["net_revenue_cents"] == totals["net_revenue_cents"]
    assert waterfall["totals"]["gross_profit_cents"] == totals["gross_profit_cents"]
    assert waterfall["totals"]["operating_profit_cents"] == totals["operating_profit_cents"]


def test_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    limited = dp.depot_profitability_report(store, *FEB, limit=2)
    assert [entry["depot_code"] for entry in limited["depots"]] == ["NORTH", "EAST"]
    assert limited["truncated"] is True
    assert limited["totals"]["economic_profit_cents"] == 14_401  # totals cover all
    single = dp.depot_profitability(store, "SOUTH", *FEB)
    assert single["rank"] == 3
    assert single["economic_profit_cents"] == -600
    assert single["fleet_economic_profit_cents"] == 14_401
    assert dp.depot_profitability(store, "unattributed", *FEB)["writeoff_cents"] == 8_000
    with raises_code(NotFoundError, "depot_not_found"):
        dp.depot_profitability(store, "WEST", *FEB)
    rows = dp.depot_profitability_rows(dp.depot_profitability_report(store, *FEB))
    assert len(rows) == 4
    north = next(row for row in rows if row["depot_code"] == "NORTH")
    assert north["prior_net_revenue_cents"] == 50_000
    assert north["reasons"] == "low_utilization"
    assert "prior" not in north
    with raises_code(ValidationError, "bad_report"):
        dp.depot_profitability_rows({"depots": [{"depot_code": "NORTH"}]})
    with raises_code(ValidationError, "bad_report"):
        dp.depot_profitability_rows({})


def test_registration_clips_exposure_wear_and_booked_time(store: Store) -> None:
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    acme = insert_customer(store, "ACME")
    asset = insert_asset(store, "GEN-9", west, power, replacement_cents=3_650_000)
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (asset,))
    # Overlapping hires merge; both clip to the registration instant.
    insert_returned_rental(
        store,
        1,
        acme,
        [asset],
        checked_out_at="2026-02-01T00:00:00Z",
        due_at="2026-02-20T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        2,
        acme,
        [asset],
        checked_out_at="2026-02-18T00:00:00Z",
        due_at="2026-02-25T00:00:00Z",
        deposit_held_cents=0,
    )
    report = dp.depot_profitability_report(store, *FEB)
    entry = by_code(report)["WEST"]
    assert entry["exposure_asset_days"] == 14.0
    assert entry["depreciation_cents"] == 14_000  # 14 days at 1,000/day
    assert entry["booked_asset_days"] == 10.0  # 15-25 Feb merged, not 5 + 7
    assert entry["utilization_percent"] == 71.43
    assert entry["prior"]["depreciation_cents"] == 0  # not yet registered
    assert entry["band"] == "no_revenue"
    assert entry["reasons"] == ["capital_without_revenue", "economic_loss"]


def test_empty_store(store: Store) -> None:
    report = dp.depot_profitability_report(store, *FEB)
    assert report["depots"] == []
    assert report["band"] == "no_revenue"
    assert report["flags"] == ["no_revenue"]
    assert report["totals"]["net_revenue_cents"] == 0
    assert report["totals"]["best_depot_code"] is None
    assert report["totals"]["worst_depot_code"] is None
    assert report["totals"]["economic_margin_percent"] is None


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    aware = dp.depot_profitability_report(
        store, datetime(2026, 2, 1, tzinfo=timezone.utc), datetime(2026, 3, 1, tzinfo=timezone.utc)
    )
    offset = dp.depot_profitability_report(
        store, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert offset["totals"] == aware["totals"]
    assert offset["starts_at"] == "2026-02-01T00:00:00Z"
    bad_windows = [
        ("2026-02-01T00:00:00.500Z", FEB[1]),
        (datetime(2026, 2, 1), FEB[1]),
        (datetime(2026, 2, 1, tzinfo=_OffsetLess()), FEB[1]),
        (10**5000, FEB[1]),
        (FEB[1], FEB[0]),
        (FEB[0], FEB[0]),
    ]
    for starts, ends in bad_windows:
        with pytest.raises(ValidationError):
            dp.depot_profitability_report(store, starts, ends)  # type: ignore[arg-type]
    for kwargs in (
        {"life_years": 0},
        {"life_years": 101},
        {"life_years": True},
        {"life_years": 10**5000},
        {"limit": 0},
        {"limit": 1001},
        {"limit": False},
    ):
        with raises_code(ValidationError, "bad_int"):
            dp.depot_profitability_report(store, *FEB, **kwargs)  # type: ignore[arg-type]
    for code in (10**5000, "", "x" * 65, "bad code!"):
        with pytest.raises(ValidationError):
            dp.depot_profitability(store, code, *FEB)  # type: ignore[arg-type]
