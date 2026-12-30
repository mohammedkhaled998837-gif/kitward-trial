"""Capacity planning, exact from supply, demand and purchase orders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_purchase_order,
    insert_reservation,
    insert_transfer,
    insert_vendor,
    raises_code,
)
from kitward.capacity_planning import capacity_planning_report, capacity_rows, cell_capacity
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-01-07T00:00:00Z"  # Wednesday; horizon starts Mon Jan 5
DAY = 86_400


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=1_000_000)
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=500_000)
    insert_asset(store, "GEN-OLD", north, power, replacement_cents=9_000_000, status="retired")
    gen_s = insert_asset(store, "GEN-S", south, power, replacement_cents=300_000)
    saw = insert_asset(store, "SAW-1", north, tool, replacement_cents=200_000)
    for asset, starts, ends, status in (
        (gen1, "2026-01-05T00:00:00Z", "2026-01-12T00:00:00Z", "confirmed"),
        (gen2, "2026-01-05T00:00:00Z", "2026-01-09T00:00:00Z", "confirmed"),
        (gen1, "2026-01-12T00:00:00Z", "2026-01-19T00:00:00Z", "confirmed"),
        (saw, "2026-01-05T00:00:00Z", "2026-01-12T00:00:00Z", "draft"),
    ):
        insert_reservation(
            store,
            customer,
            [(asset, 10000)],
            starts_at=starts,
            ends_at=ends,
            status=status,
            quoted_cents=70_000,
        )
    for asset, starts, ends, status in (
        (gen1, "2026-01-06T00:00:00Z", "2026-01-08T00:00:00Z", "waiting"),
        (gen2, "2026-01-05T00:00:00Z", "2026-01-12T00:00:00Z", "cancelled"),
    ):
        store.connection.execute(
            "INSERT INTO waitlist_entries(customer_id, asset_id, starts_at, ends_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')",
            (customer, asset, starts, ends, status),
        )
    insert_maintenance_order(
        store, gen2, "2026-01-09T00:00:00Z", "scheduled", 0, ends_at="2026-01-12T00:00:00Z"
    )
    insert_maintenance_order(
        store, gen1, "2026-01-05T00:00:00Z", "cancelled", 0, ends_at="2026-01-12T00:00:00Z"
    )
    insert_transfer(
        store,
        gen_s,
        datetime(2026, 1, 12, tzinfo=timezone.utc),
        datetime(2026, 1, 14, tzinfo=timezone.utc),
        "planned",
        from_depot_id=south,
        to_depot_id=north,
    )
    vendor = insert_vendor(store, "VEND-1", "Vendor One")
    orders = (
        ("placed", 2, 400_000, "2026-01-06T00:00:00Z"),
        ("placed", 1, 100_000, None),
        ("placed", 3, 100_000, "2026-01-20T00:00:00Z"),
        ("draft", 5, 100_000, "2026-01-06T00:00:00Z"),
    )
    for status, quantity, unit_cost, expected in orders:
        po_id, _line = insert_purchase_order(
            store,
            vendor,
            power,
            status=status,
            ordered_at="2026-01-01T00:00:00Z",
            quantity=quantity,
            received=0,
            unit_cost_cents=unit_cost,
        )
        store.connection.execute(
            "UPDATE purchase_orders SET expected_at = ? WHERE id = ?", (expected, po_id)
        )


def _report(store: Store, **kwargs: object) -> dict:
    options: dict[str, object] = {"as_of": AS_OF, "horizon_weeks": 2, "lead_time_days": 7}
    options.update(kwargs)
    return capacity_planning_report(store, **options)  # type: ignore[arg-type]


def _cell(report: dict, depot: str, category: str) -> dict:
    return next(
        c for c in report["cells"] if c["depot_code"] == depot and c["category_code"] == category
    )


def test_plan_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = _report(store)
    assert audit_count(store) == before  # read-only
    assert report["horizon_start"] == "2026-01-05T00:00:00Z"
    assert report["horizon_end"] == "2026-01-19T00:00:00Z"
    assert [(c["depot_code"], c["category_code"]) for c in report["cells"]] == [
        ("NORTH", "POWER"),
        ("NORTH", "TOOL"),
        ("SOUTH", "POWER"),
    ]

    north = _cell(report, "NORTH", "POWER")
    assert north["current_fleet"] == 2
    week1, week2 = north["weeks"]
    assert week1["maintenance_downtime_seconds"] == 3 * DAY
    assert week1["effective_fleet"] == 1.57  # 11 of 14 asset-days
    assert week1["committed_seconds"] == 11 * DAY
    assert week1["waitlist_seconds"] == 2 * DAY
    assert week1["demand_asset_days"] == 13.0
    assert week1["peak_concurrent_demand"] == 3
    assert week1["required_fleet"] == 3  # max(peak 3, ceil(13 / 4.9))
    assert week1["shortfall_units"] == 2  # ceil(3 - 11/7)
    assert week1["utilisation_percent"] == 118.18
    assert week1["status"] == "shortfall"
    # Week two gains GEN-S from Jan 14: 19 effective asset-days.
    assert week2["effective_fleet"] == 2.71
    assert week2["demand_asset_days"] == 7.0
    assert week2["peak_concurrent_demand"] == 1
    assert week2["required_fleet"] == 2  # ceil(7 / 4.9)
    assert week2["shortfall_units"] == 0
    assert week2["surplus_units"] == 0
    assert week2["utilisation_percent"] == 36.84
    assert week2["status"] == "balanced"
    assert north["max_shortfall_units"] == 2
    assert north["first_shortfall_week_start"] == "2026-01-05T00:00:00Z"
    assert north["order_by"] == "2025-12-29T00:00:00Z"
    assert north["order_overdue"] is True
    assert north["estimated_capital_cents"] == 1_500_000  # 2 x avg 750,000
    assert north["action"] == "acquire"

    tool = _cell(report, "NORTH", "TOOL")
    assert tool["weeks"][0]["demand_asset_days"] == 0.0  # draft is not demand
    assert tool["weeks"][0]["surplus_units"] == 1
    assert tool["weeks"][0]["status"] == "idle"
    assert tool["redeployable_surplus_units"] == 1
    assert tool["action"] == "redeploy"
    assert tool["order_by"] is None

    south = _cell(report, "SOUTH", "POWER")
    assert south["weeks"][0]["effective_fleet"] == 1.0
    assert south["weeks"][0]["surplus_units"] == 1
    assert south["weeks"][1]["effective_fleet"] == 0.0  # in transit, then north
    assert south["weeks"][1]["utilisation_percent"] is None
    assert south["redeployable_surplus_units"] == 0
    assert south["action"] == "hold"

    power = next(c for c in report["by_category"] if c["category_code"] == "POWER")
    assert power["current_fleet"] == 3
    assert power["max_required_fleet"] == 3
    assert power["max_shortfall_units"] == 2
    assert power["purchase_units_in_horizon"] == 2
    assert power["purchase_units_overdue"] == 0
    assert power["purchase_units_undated"] == 1
    assert power["purchase_units_after_horizon"] == 3
    assert power["purchase_cost_cents"] == 800_000
    assert power["max_shortfall_after_purchase_units"] == 0
    empty = next(c for c in report["by_category"] if c["category_code"] == "EMPTY")
    assert empty["current_fleet"] == 0
    assert empty["max_shortfall_units"] == 0

    totals = report["totals"]
    assert totals["max_weekly_shortfall_units"] == 2
    assert totals["recommended_additional_units"] == 2
    assert totals["estimated_capital_cents"] == 1_500_000
    assert totals["redeployable_surplus_units"] == 1
    assert totals["max_shortfall_after_purchase_units"] == 0
    assert totals["overdue_transfers"] == 0


def test_target_lead_rows_limit_and_filters(store: Store) -> None:
    _seed(store)
    strict = _report(store, target_utilization_percent=40)
    week1 = _cell(strict, "NORTH", "POWER")["weeks"][0]
    assert week1["required_fleet"] == 5  # ceil(13 / 2.8)
    assert week1["shortfall_units"] == 4  # ceil(5 - 11/7)
    no_lead = _report(store, lead_time_days=0)
    assert _cell(no_lead, "NORTH", "POWER")["order_by"] == "2026-01-05T00:00:00Z"

    rows = capacity_rows(_report(store))
    assert len(rows) == 6
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["shortfall_units"] == 2
    assert rows[0]["status"] == "shortfall"
    with raises_code(ValidationError, "bad_report"):
        capacity_rows({"cells": [{"weeks": [{"nope": 1}]}]})

    limited = _report(store, limit=1)
    assert len(limited["cells"]) == 1
    assert limited["cells_truncated"] is True
    assert limited["totals"]["recommended_additional_units"] == 2
    assert len(_report(store, depot_code="NORTH")["cells"]) == 2
    assert len(_report(store, category_code="POWER")["cells"]) == 2
    offset = capacity_planning_report(
        store, as_of="2026-01-07T02:00:00+02:00", horizon_weeks=2, lead_time_days=7
    )
    assert offset["totals"] == _report(store)["totals"]
    single = cell_capacity(store, "NORTH", "POWER", as_of=AS_OF, horizon_weeks=2)
    assert single["max_shortfall_units"] == 2
    zero = cell_capacity(store, "SOUTH", "TOOL", as_of=AS_OF, horizon_weeks=2)
    assert zero["current_fleet"] == 0
    assert zero["weeks"] == []
    assert zero["action"] == "hold"
    with raises_code(NotFoundError, "depot_not_found"):
        _report(store, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        cell_capacity(store, "NORTH", "NOPE", as_of=AS_OF)


def test_overdue_transfer_and_purchase(store: Store) -> None:
    east = insert_depot(store, "EAST")
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", east, power, replacement_cents=100_000)
    insert_transfer(
        store,
        asset,
        datetime(2025, 12, 29, tzinfo=timezone.utc),
        datetime(2026, 1, 2, tzinfo=timezone.utc),
        "in_transit",
        from_depot_id=east,
        to_depot_id=west,
    )
    vendor = insert_vendor(store, "VEND-1", "Vendor One")
    po_id, _line = insert_purchase_order(
        store,
        vendor,
        power,
        status="partially_received",
        ordered_at="2025-12-20T00:00:00Z",
        quantity=3,
        received=2,
        unit_cost_cents=50_000,
    )
    store.connection.execute(
        "UPDATE purchase_orders SET expected_at = '2026-01-01T00:00:00Z' WHERE id = ?",
        (po_id,),
    )
    report = capacity_planning_report(store, as_of=AS_OF, horizon_weeks=1)
    assert report["totals"]["overdue_transfers"] == 1
    assert _cell(report, "EAST", "POWER")["weeks"][0]["effective_fleet"] == 0.0
    west_cell = _cell(report, "WEST", "POWER")
    assert west_cell["current_fleet"] == 0
    assert west_cell["weeks"][0]["effective_fleet"] == 1.0
    power_row = report["by_category"][0]
    assert power_row["purchase_units_in_horizon"] == 1  # 3 ordered, 2 received
    assert power_row["purchase_units_overdue"] == 1
    assert power_row["purchase_cost_cents"] == 50_000


def test_empty_store_and_validation(store: Store) -> None:
    report = capacity_planning_report(store, as_of=AS_OF, horizon_weeks=2)
    assert report["cells"] == []
    assert report["by_category"] == []
    assert report["totals"]["recommended_additional_units"] == 0
    assert report["totals"]["estimated_capital_cents"] == 0
    for kwargs in (
        {"horizon_weeks": 0},
        {"horizon_weeks": 53},
        {"horizon_weeks": True},
        {"horizon_weeks": 10**5000},
        {"target_utilization_percent": 0},
        {"target_utilization_percent": 101},
        {"lead_time_days": -1},
        {"lead_time_days": 366},
        {"limit": 0},
        {"limit": 10**5000},
    ):
        with raises_code(ValidationError, "bad_int"):
            capacity_planning_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        capacity_planning_report(store, as_of="2026-01-07T00:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        capacity_planning_report(store, as_of=datetime(2026, 1, 7))

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def tzname(self, dt: datetime | None) -> str | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        capacity_planning_report(store, as_of=datetime(2026, 1, 7, tzinfo=OffsetLess()))
    with pytest.raises(ValidationError):
        capacity_planning_report(store, as_of="not-a-time")
