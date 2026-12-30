"""Fleet mix optimisation, exact from demand and peak concurrency."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_reservation,
    insert_returned_rental,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.fleet_mix import category_mix, fleet_mix_report, mix_rows
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-01-11T00:00:00Z"  # ten days


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=1_000_000)
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=1_000_000)
    insert_asset(store, "GEN-OLD", north, power, replacement_cents=9_000_000, status="retired")
    lifts = [
        insert_asset(store, f"LIFT-{index}", north, lift, replacement_cents=500_000)
        for index in range(1, 5)
    ]
    saw = insert_asset(store, "SAW-1", north, tool, replacement_cents=300_000)
    insert_returned_rental(
        store,
        1,
        customer,
        [gen1],
        checked_out_at=START,
        due_at="2026-01-06T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        2,
        customer,
        [gen2],
        checked_out_at="2026-01-03T00:00:00Z",
        due_at="2026-01-08T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        3,
        customer,
        [lifts[0]],
        checked_out_at="2026-01-02T00:00:00Z",
        due_at="2026-01-04T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        4,
        customer,
        [saw],
        checked_out_at=START,
        due_at="2026-01-10T00:00:00Z",
        deposit_held_cents=0,
    )
    # A draft hire is not demand.
    insert_reservation(
        store,
        customer,
        [(lifts[1], 10000)],
        starts_at=START,
        ends_at=END,
        status="draft",
        quoted_cents=100_000,
    )
    insert_charge(store, 1, "rental", 50_001, "2026-01-05T00:00:00Z")
    insert_charge(store, 2, "damage", -1, "2026-01-05T00:00:00Z")
    insert_charge(store, 3, "rental", 20_000, "2026-01-03T00:00:00Z")
    insert_charge(store, 4, "rental", 90_000, "2026-01-05T00:00:00Z")
    insert_charge(store, 4, "rental", 777, END)  # at the end: excluded


def _entry(report: dict, code: str) -> dict:
    return next(e for e in report["categories"] if e["category_code"] == code)


def test_recommendations_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = fleet_mix_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert report["window_seconds"] == 10 * 86_400
    assert report["target_utilization_percent"] == 70

    power = _entry(report, "POWER")
    assert power["rentable_fleet"] == 2
    assert power["retired_count"] == 1
    assert power["demand_asset_days"] == 10.0
    assert power["average_concurrent_demand"] == 1.0
    assert power["peak_concurrent_demand"] == 2
    assert power["utilisation_percent"] == 50.0
    assert power["required_for_target"] == 2  # ceil(10 / 7)
    assert power["recommended_fleet"] == 2
    assert power["action"] == "hold"
    assert power["revenue_cents"] == 50_000
    assert power["revenue_per_rentable_asset_cents"] == 25_000.0
    assert power["capital_delta_cents"] == 0
    scenarios = {s["fleet_size"]: s for s in power["scenarios"]}
    assert scenarios[1]["utilisation_percent"] == 100.0
    assert scenarios[1]["peak_shortfall"] == 1
    assert scenarios[1]["meets_target"] is False
    assert scenarios[2]["meets_target"] is True
    assert scenarios[2]["meets_peak"] is True

    lift = _entry(report, "LIFT")
    assert lift["rentable_fleet"] == 4
    assert lift["demand_asset_days"] == 2.0
    assert lift["utilisation_percent"] == 5.0
    assert lift["recommended_fleet"] == 1
    assert lift["delta"] == -3
    assert lift["action"] == "reduce"
    assert lift["projected_utilisation_percent"] == 20.0
    assert lift["capital_delta_cents"] == -1_500_000

    tool = _entry(report, "TOOL")
    assert tool["demand_asset_days"] == 9.0
    assert tool["required_for_target"] == 2  # ceil(9 / 7)
    assert tool["recommended_fleet"] == 2
    assert tool["action"] == "expand"
    assert tool["projected_utilisation_percent"] == 45.0
    assert tool["capital_delta_cents"] == 300_000
    assert tool["revenue_cents"] == 90_000

    empty = _entry(report, "EMPTY")
    assert empty["rentable_fleet"] == 0
    assert empty["recommended_fleet"] == 0
    assert empty["utilisation_percent"] is None
    assert empty["capital_delta_cents"] is None

    totals = report["totals"]
    assert totals["rentable_fleet"] == 7
    assert totals["recommended_fleet"] == 5
    assert totals["delta"] == -2
    assert totals["expand_categories"] == 1
    assert totals["reduce_categories"] == 1
    assert totals["hold_categories"] == 2
    assert totals["demand_seconds"] == 21 * 86_400
    assert totals["utilisation_percent"] == 30.0
    assert totals["revenue_cents"] == 160_000


def test_target_and_peak_drive_recommendation(store: Store) -> None:
    _seed(store)
    strict = fleet_mix_report(store, START, END, target_utilization_percent=40)
    assert _entry(strict, "POWER")["required_for_target"] == 3  # ceil(10 / 4)
    assert _entry(strict, "POWER")["action"] == "expand"
    loose = fleet_mix_report(store, START, END, target_utilization_percent=100)
    # Peak still binds POWER at two even when utilisation allows one.
    assert _entry(loose, "POWER")["required_for_target"] == 1
    assert _entry(loose, "POWER")["recommended_fleet"] == 2


def test_single_category_rows_and_limit(store: Store) -> None:
    _seed(store)
    entry = category_mix(store, "LIFT", START, END)
    assert entry["recommended_fleet"] == 1
    assert entry["target_utilization_percent"] == 70
    report = fleet_mix_report(store, START, END, limit=2)
    assert len(report["categories"]) == 2
    assert report["categories_truncated"] is True
    assert report["totals"]["category_count"] == 4
    rows = mix_rows(fleet_mix_report(store, START, END))
    assert [row["category_code"] for row in rows] == ["EMPTY", "LIFT", "POWER", "TOOL"]
    assert rows[1]["action"] == "reduce"
    with raises_code(ValidationError, "bad_report"):
        mix_rows({"categories": [{"nope": 1}]})
    with raises_code(NotFoundError, "category_not_found"):
        category_mix(store, "NOPE", START, END)


def test_depot_filter_and_offset_equivalence(store: Store) -> None:
    _seed(store)
    south = insert_depot(store, "SOUTH")
    power_id = store.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
    assert power_id is not None
    insert_asset(store, "GEN-S", south, int(power_id["id"]), replacement_cents=100_000)
    north = fleet_mix_report(store, START, END, depot_code="NORTH")
    assert _entry(north, "POWER")["rentable_fleet"] == 2
    south_report = fleet_mix_report(store, START, END, depot_code="SOUTH")
    assert _entry(south_report, "POWER")["rentable_fleet"] == 1
    assert _entry(south_report, "POWER")["demand_seconds"] == 0
    assert _entry(south_report, "POWER")["recommended_fleet"] == 0
    offset = fleet_mix_report(store, "2026-01-01T02:00:00+02:00", "2026-01-11T02:00:00+02:00")
    assert offset["totals"] == fleet_mix_report(store, START, END)["totals"]
    aware = fleet_mix_report(
        store,
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=10),
    )
    assert aware["starts_at"] == START
    with raises_code(NotFoundError, "depot_not_found"):
        fleet_mix_report(store, START, END, depot_code="NOPE")


def test_empty_store_and_validation(store: Store) -> None:
    report = fleet_mix_report(store, START, END)
    assert report["categories"] == []
    assert report["totals"]["rentable_fleet"] == 0
    assert report["totals"]["utilisation_percent"] is None
    with raises_code(ValidationError, "bad_window"):
        fleet_mix_report(store, END, START)
    with raises_code(ValidationError, "bad_time"):
        fleet_mix_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        fleet_mix_report(store, datetime(2026, 1, 1), END)
    for target in (0, 101, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            fleet_mix_report(store, START, END, target_utilization_percent=target)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        fleet_mix_report(store, START, END, limit=10**5000)
    with pytest.raises(ValidationError):
        fleet_mix_report(store, "2020-01-01T00:00:00Z", "2031-01-01T00:00:00Z")
