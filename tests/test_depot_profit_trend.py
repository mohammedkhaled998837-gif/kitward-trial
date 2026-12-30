"""Depot profit trend: exact months, split, write-offs, slope and direction."""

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
from kitward.depot_profit_trend import (
    depot_profit_trend,
    depot_profit_trend_report,
    depot_profit_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, power)

    insert_returned_rental(
        store, 1, customer, [gen],
        checked_out_at="2026-01-02T09:00:00Z", due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )  # fmt: skip
    for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
        insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

    insert_returned_rental(
        store, 2, customer, [saw],
        checked_out_at="2026-01-02T09:00:00Z", due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )  # fmt: skip
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared hire: NORTH takes the odd cent (earlier depot code).
    insert_returned_rental(
        store, 3, customer, [saw, gen2],
        checked_out_at="2026-01-03T09:00:00Z", due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )  # fmt: skip
    insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")

    # No lines: unattributed, never guessed onto a depot.
    insert_returned_rental(
        store, 4, customer, [],
        checked_out_at="2026-02-02T09:00:00Z", due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )  # fmt: skip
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


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["depot_code"]: row for row in report["depots"]}


def test_monthly_operating_profit_slope_and_direction_exact(world: Store) -> None:
    before = audit_count(world)
    report = depot_profit_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert [s["month"] for s in report["months"]] == [
        "2026-01", "2026-02", "2026-03", "2026-04",
    ]  # fmt: skip
    assert all(s["complete"] for s in report["months"])
    assert [(r["rank"], r["depot_code"]) for r in report["depots"]] == [
        (1, "NORTH"), (2, "SOUTH"), (3, "unattributed"), (4, "EAST"),
    ]  # fmt: skip
    rows = _by_code(report)

    north = rows["NORTH"]
    assert [m["net_revenue_cents"] for m in north["months"]] == [15001, 20000, 30000, 40000]
    assert [m["maintenance_cents"] for m in north["months"]] == [0, 5000, 0, 0]
    assert [m["operating_profit_cents"] for m in north["months"]] == [15001, 15000, 30000, 40000]
    assert [m["cumulative_operating_profit_cents"] for m in north["months"]] == [
        15001, 30001, 60001, 100001,
    ]  # fmt: skip
    assert north["gross_revenue_cents"] == 110001
    assert north["credits_cents"] == 5000
    assert north["net_revenue_cents"] == 105001
    assert north["gross_profit_cents"] == 100001
    assert north["operating_profit_cents"] == 100001
    assert north["committed_maintenance_cents"] == 9999  # memo, never subtracted
    assert north["rental_cents"] == 105001
    assert north["damage_cents"] == 0
    assert north["charge_count"] == 7
    assert north["operating_margin_percent"] == 95.24
    assert north["band"] == "strong"
    assert north["direction"] == "improving"
    assert north["slope_cents_per_month"] == 8999.7
    assert north["intercept_cents"] == 11500.7
    assert north["mean_monthly_operating_profit_cents"] == 25000.25
    assert north["first_half_operating_profit_cents"] == 30001
    assert north["second_half_operating_profit_cents"] == 70000
    assert north["momentum_cents"] == 39999
    assert north["momentum_percent"] == 133.33
    assert north["operating_profit_share_percent"] == 50.25
    assert north["first_half_share_percent"] == 30.07
    assert north["second_half_share_percent"] == 70.55
    assert north["share_change_points"] == 40.48
    assert north["peak_month"] == "2026-04"
    assert north["trough_month"] == "2026-02"
    assert north["growth_streak_months"] == 2
    assert north["reasons"] == []
    february = north["months"][1]
    assert february["operating_margin_percent"] == 75.0
    assert february["maintenance_share_percent"] == 25.0
    assert february["credit_rate_percent"] == 20.0
    assert february["share_of_fleet_operating_profit_percent"] == 30.13
    assert february["change_cents"] == -1

    south = rows["SOUTH"]
    assert [m["operating_profit_cents"] for m in south["months"]] == [35000, 30000, 20000, 10000]
    assert south["net_revenue_cents"] == 105000
    assert south["maintenance_cents"] == 10000
    assert south["committed_maintenance_cents"] == 2000
    assert south["operating_profit_cents"] == 95000
    assert south["operating_margin_percent"] == 90.48
    assert south["direction"] == "declining"
    assert south["slope_cents_per_month"] == -8500.0
    assert south["intercept_cents"] == 36500.0
    assert south["momentum_cents"] == -35000
    assert south["momentum_percent"] == -53.85
    assert south["volatility_cents"] == 9601.43
    assert south["coefficient_of_variation_percent"] == 40.43
    assert south["decline_streak_months"] == 3
    assert south["share_change_points"] == -34.91
    assert south["reasons"] == ["declining", "share_falling"]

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
    assert [m["active_depot_count"] for m in fleet] == [2, 2, 2, 2]
    assert fleet[1]["operating_margin_percent"] == 86.15
    totals = report["totals"]
    assert totals["depot_count"] == 3
    assert totals["entry_count"] == 4
    assert totals["active_depot_count"] == 2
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
    assert totals["top_depot"] == "NORTH"
    assert totals["direction_counts"] == {
        "improving": 1, "stable": 0, "declining": 2, "insufficient_data": 1,
    }  # fmt: skip
    # Depot rows plus unattributed reconcile to the fleet, every month.
    for index, month in enumerate(fleet):
        assert (
            sum(r["months"][index]["operating_profit_cents"] for r in report["depots"])
            == month["operating_profit_cents"]
        )


def test_limit_filter_single_and_rows(world: Store) -> None:
    limited = depot_profit_trend_report(world, START, END, limit=2)
    assert [r["depot_code"] for r in limited["depots"]] == ["NORTH", "SOUTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["operating_profit_cents"] == 199001  # totals cover all

    filtered = depot_profit_trend_report(world, START, END, depot_code="SOUTH")
    assert [r["depot_code"] for r in filtered["depots"]] == ["SOUTH"]
    assert filtered["depots"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["operating_profit_cents"] == 199001

    single = depot_profit_trend(world, "unattributed", START, END)
    assert single["depot"]["depot_code"] == "unattributed"
    assert single["depot"]["rank"] == 3
    assert single["totals"]["top_depot"] == "NORTH"

    rows = depot_profit_trend_rows(depot_profit_trend_report(world, START, END))
    assert len(rows) == 16
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["operating_profit_cents"] == 15001
    assert sum(r["operating_profit_cents"] for r in rows) == 199001
    with raises_code(ValidationError, "bad_report"):
        depot_profit_trend_rows({"depots": [{"depot_code": "NORTH"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_profit_trend_rows({})


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    partial = depot_profit_trend_report(
        world, datetime(2026, 1, 15, tzinfo=timezone.utc), datetime(2026, 4, 1, tzinfo=timezone.utc)
    )
    assert [s["complete"] for s in partial["months"]] == [False, True, True]
    # January charges/maintenance fall before the window; the shared hire too.
    assert partial["fleet_months"][0]["operating_profit_cents"] == 0
    offset = timezone(timedelta(hours=2))
    shifted = depot_profit_trend_report(world, START.astimezone(offset), END.astimezone(offset))
    assert shifted["totals"] == depot_profit_trend_report(world, START, END)["totals"]
    assert shifted["starts_at"] == "2026-01-01T00:00:00Z"
    # ISO text with an offset normalises the same way.
    text = depot_profit_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert text["totals"] == shifted["totals"]


def test_writeoff_only_unattributed_row(store: Store) -> None:
    insert_depot(store, "NORTH")
    customer = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store, 1, customer, [],
        checked_out_at="2026-01-02T09:00:00Z", due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )  # fmt: skip
    insert_payment(store, customer, 1, "writeoff", 5000, "2026-02-15T09:00:00Z")
    report = depot_profit_trend_report(store, START, END)
    rows = _by_code(report)
    assert rows["unattributed"]["operating_profit_cents"] == -5000
    assert rows["unattributed"]["band"] == "no_revenue"
    assert rows["unattributed"]["reasons"] == ["loss_making", "no_revenue", "writeoffs_present"]
    assert report["totals"]["operating_profit_cents"] == -5000
    assert report["totals"]["top_depot"] == "NORTH"


def test_empty_store(store: Store) -> None:
    report = depot_profit_trend_report(store, START, END)
    assert report["depots"] == []
    assert report["totals"]["operating_profit_cents"] == 0
    assert report["totals"]["top_depot"] is None
    assert [m["operating_profit_cents"] for m in report["fleet_months"]] == [0, 0, 0, 0]
    with raises_code(NotFoundError, "depot_not_found"):
        depot_profit_trend_report(store, START, END, depot_code="unattributed")


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        depot_profit_trend_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_profit_trend_report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        depot_profit_trend_report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        depot_profit_trend_report(world, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        depot_profit_trend_report(world, datetime(2026, 1, 1), END)  # naive
    with raises_code(ValidationError, "bad_time"):
        depot_profit_trend_report(world, 10**5000, END)  # type: ignore[arg-type]

    class NoOffset(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def tzname(self, dt: datetime | None) -> str | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        depot_profit_trend_report(world, datetime(2026, 1, 1, tzinfo=NoOffset()), END)
    with raises_code(ValidationError, "bad_int"):
        depot_profit_trend_report(world, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        depot_profit_trend_report(world, START, END, limit=True)
    with raises_code(ValidationError, "bad_int"):
        depot_profit_trend_report(world, START, END, limit=10**5000)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_profit_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "depot_not_found"):
        depot_profit_trend(world, "NOWHERE", START, END)
