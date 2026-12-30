"""Maintenance cost analysis: exact cost, downtime, repeats and revenue."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    raises_code,
)
from kitward import maintenance_costs
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 2, 1, tzinfo=UTC)
END = datetime(2026, 3, 1, tzinfo=UTC)


def _order(
    store: Store,
    asset_id: int,
    kind: str,
    starts_at: str,
    ends_at: str,
    status: str,
    cost_cents: int,
) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (asset_id, kind, starts_at, ends_at, status, cost_cents),
    )


def _reading(store: Store, asset_id: int, delta: int, recorded_at: str) -> None:
    store.connection.execute(
        "INSERT INTO meter_readings(asset_id, meter_hours, previous_meter_hours, "
        "delta_hours, source, recorded_by, recorded_at, created_at) "
        "VALUES (?, ?, 0, ?, 'manual', 'tester', ?, ?)",
        (asset_id, delta, delta, recorded_at, recorded_at),
    )


def _rental_charge(
    store: Store,
    customer_id: int,
    lines: list[tuple[int, int]],
    kind: str,
    amount_cents: int,
    created_at: str,
) -> None:
    reservation_id = insert_reservation(
        store,
        customer_id,
        lines,
        starts_at="2026-02-10T09:00:00Z",
        ends_at="2026-02-12T09:00:00Z",
        status="fulfilled",
        quoted_cents=amount_cents,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2026-02-10T09:00:00Z', "
        "'2026-02-12T09:00:00Z', '2026-02-12T09:00:00Z', 'returned', ?)",
        (reservation_id, created_at),
    )
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
        (int(cursor.lastrowid or 0), kind, amount_cents, created_at),
    )


@pytest.fixture()
def world(store: Store) -> Store:
    """February 2026: two POWER assets, one HYDRAULIC, one idle POWER."""
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    hydraulic = insert_category(store, "HYDRAULIC")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", depot, power)
    gen2 = insert_asset(store, "GEN-2", depot, power)
    exc = insert_asset(store, "EXC-1", depot, hydraulic)
    insert_asset(store, "IDLE-1", depot, power)
    with store.transaction():
        # Before the window: no cost, but the predecessor for a repeat.
        _order(
            store,
            gen1,
            "Hydraulic leak",
            "2026-01-20T09:00:00Z",
            "2026-01-21T09:00:00Z",
            "done",
            5000,
        )
        _order(
            store,
            gen1,
            "hydraulic leak",
            "2026-02-03T09:00:00Z",
            "2026-02-05T09:00:00Z",
            "done",
            30000,
        )
        _order(
            store,
            gen1,
            "Hydraulic leak",
            "2026-02-20T09:00:00Z",
            "2026-02-21T21:00:00Z",
            "done",
            10000,
        )
        _order(store, gen1, "service", "2026-02-25T09:00:00Z", "2026-02-25T21:00:00Z", "done", 5000)
        _order(
            store,
            gen2,
            "engine repair",
            "2026-02-10T09:00:00Z",
            "2026-02-11T09:00:00Z",
            "done",
            20000,
        )
        _order(
            store,
            gen2,
            "engine repair",
            "2026-02-15T09:00:00Z",
            "2026-02-16T09:00:00Z",
            "scheduled",
            7000,
        )
        _order(
            store,
            gen2,
            "engine repair",
            "2026-02-17T09:00:00Z",
            "2026-02-18T09:00:00Z",
            "cancelled",
            9999,
        )
        # Starts in the window, finishes after it: cost in full, clipped down.
        _order(
            store,
            exc,
            "pump overhaul",
            "2026-02-27T00:00:00Z",
            "2026-03-05T00:00:00Z",
            "done",
            60000,
        )
        _reading(store, gen1, 999, "2026-01-15T09:00:00Z")
        _reading(store, gen1, 100, "2026-02-10T09:00:00Z")
        _reading(store, gen1, 50, "2026-02-28T09:00:00Z")
        _reading(store, gen2, 40, "2026-02-12T09:00:00Z")
        # Split across two lines, remainder cent to GEN-1 by code order.
        _rental_charge(
            store,
            customer,
            [(gen1, 10000), (gen2, 15000)],
            "rental",
            100001,
            "2026-02-12T09:00:00Z",
        )
        _rental_charge(store, customer, [(gen1, 10000)], "rental", 20000, "2026-02-18T09:00:00Z")
        _rental_charge(store, customer, [(gen1, 10000)], "late", 5000, "2026-02-18T10:00:00Z")
        _rental_charge(store, customer, [(gen1, 10000)], "rental", 7777, "2026-01-18T09:00:00Z")
        _rental_charge(store, customer, [(exc, 30000)], "rental", 30000, "2026-02-14T09:00:00Z")
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["asset_code"]: row for row in report["assets"]}


def test_asset_figures_exact(world: Store) -> None:
    report = maintenance_costs.maintenance_cost_report(world, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["window_seconds"] == 28 * 86400
    assert [row["asset_code"] for row in report["assets"]] == [
        "EXC-1",
        "GEN-1",
        "GEN-2",
        "IDLE-1",
    ]
    rows = _by_code(report)

    gen1 = rows["GEN-1"]
    assert gen1["maintenance_orders"] == 3
    assert gen1["maintenance_cost_cents"] == 45000
    assert gen1["average_order_cost_cents"] == 15000.0
    assert gen1["downtime_seconds"] == 4 * 86400
    assert gen1["downtime_days"] == 4.0
    assert gen1["downtime_percent"] == 14.29
    assert gen1["meter_hours"] == 150
    assert gen1["meter_readings"] == 2
    assert gen1["cost_per_meter_hour_cents"] == 300.0
    assert gen1["rental_count"] == 2
    assert gen1["rental_revenue_cents"] == 70001
    assert gen1["net_cents"] == 25001
    assert gen1["cost_to_revenue_percent"] == 64.28
    assert gen1["repeat_failures"] == 2
    assert gen1["has_repeat_failure"] is True
    assert gen1["by_kind"] == [
        {
            "kind": "Hydraulic leak",
            "orders": 2,
            "cost_cents": 40000,
            "downtime_seconds": 302400,
            "repeat_failures": 2,
        },
        {
            "kind": "service",
            "orders": 1,
            "cost_cents": 5000,
            "downtime_seconds": 43200,
            "repeat_failures": 0,
        },
    ]
    assert [entry["kind"] for entry in gen1["repeat_kinds"]] == ["Hydraulic leak"]

    gen2 = rows["GEN-2"]
    assert gen2["maintenance_cost_cents"] == 20000
    assert gen2["open_orders"] == 1
    assert gen2["committed_cents"] == 7000
    assert gen2["downtime_days"] == 1.0
    assert gen2["downtime_percent"] == 3.57
    assert gen2["cost_per_meter_hour_cents"] == 500.0
    assert gen2["rental_revenue_cents"] == 50000
    assert gen2["net_cents"] == 30000
    assert gen2["cost_to_revenue_percent"] == 40.0
    assert gen2["repeat_failures"] == 0

    exc = rows["EXC-1"]
    assert exc["maintenance_cost_cents"] == 60000
    assert exc["downtime_seconds"] == 2 * 86400
    assert exc["downtime_percent"] == 7.14
    assert exc["meter_hours"] == 0
    assert exc["cost_per_meter_hour_cents"] is None
    assert exc["net_cents"] == -30000
    assert exc["cost_to_revenue_percent"] == 200.0

    idle = rows["IDLE-1"]
    assert idle["maintenance_orders"] == 0
    assert idle["maintenance_cost_cents"] == 0
    assert idle["average_order_cost_cents"] is None
    assert idle["downtime_days"] == 0.0
    assert idle["rental_revenue_cents"] == 0
    assert idle["cost_to_revenue_percent"] is None
    assert idle["by_kind"] == []


def test_category_and_total_rollups_exact(world: Store) -> None:
    report = maintenance_costs.maintenance_cost_report(world, START, END)
    categories = {row["category_code"]: row for row in report["categories"]}
    assert [row["category_code"] for row in report["categories"]] == ["POWER", "HYDRAULIC"]

    power = categories["POWER"]
    assert power["asset_count"] == 3
    assert power["maintenance_orders"] == 4
    assert power["maintenance_cost_cents"] == 65000
    assert power["downtime_seconds"] == 5 * 86400
    assert power["downtime_percent"] == 5.95
    assert power["meter_hours"] == 190
    assert power["cost_per_meter_hour_cents"] == 342.11
    assert power["rental_revenue_cents"] == 120001
    assert power["net_cents"] == 55001
    assert power["repeat_failures"] == 2
    assert power["assets_with_repeats"] == 1
    assert power["open_orders"] == 1
    assert power["committed_cents"] == 7000

    hydraulic = categories["HYDRAULIC"]
    assert hydraulic["asset_count"] == 1
    assert hydraulic["maintenance_cost_cents"] == 60000
    assert hydraulic["downtime_percent"] == 7.14
    assert hydraulic["cost_per_meter_hour_cents"] is None

    totals = report["totals"]
    assert totals["asset_count"] == 4
    assert totals["maintenance_orders"] == 5
    assert totals["maintenance_cost_cents"] == 125000
    assert totals["downtime_seconds"] == 7 * 86400
    assert totals["downtime_percent"] == 6.25
    assert totals["meter_hours"] == 190
    assert totals["rental_revenue_cents"] == 150001
    assert totals["net_cents"] == 25001
    assert totals["cost_to_revenue_percent"] == 83.33
    assert totals["repeat_failures"] == 2
    assert totals["assets_with_repeats"] == 1
    # Asset rows reconcile to the totals to the cent.
    assert sum(row["maintenance_cost_cents"] for row in report["assets"]) == 125000
    assert sum(row["rental_revenue_cents"] for row in report["assets"]) == 150001


def test_repeat_window_is_configurable(world: Store) -> None:
    # Gaps of 14 and 17 days: repeats at 90 days, none at 10.
    narrow = maintenance_costs.maintenance_cost_report(world, START, END, repeat_window_days=10)
    assert _by_code(narrow)["GEN-1"]["repeat_failures"] == 0
    assert narrow["totals"]["assets_with_repeats"] == 0
    exact = maintenance_costs.maintenance_cost_report(world, START, END, repeat_window_days=14)
    assert _by_code(exact)["GEN-1"]["repeat_failures"] == 1


def test_filters_and_iso_text_window(world: Store) -> None:
    one = maintenance_costs.maintenance_cost_report(
        world,
        "2026-02-01T02:00:00+02:00",
        "2026-03-01T00:00:00Z",
        asset_code="GEN-1",
    )
    assert [row["asset_code"] for row in one["assets"]] == ["GEN-1"]
    assert one["totals"]["maintenance_cost_cents"] == 45000
    assert one["categories"][0]["category_code"] == "POWER"
    assert one["categories"][0]["asset_count"] == 1

    power = maintenance_costs.maintenance_cost_report(world, START, END, category_code="POWER")
    assert {row["asset_code"] for row in power["assets"]} == {"GEN-1", "GEN-2", "IDLE-1"}
    assert power["totals"]["maintenance_cost_cents"] == 65000

    mismatch = maintenance_costs.maintenance_cost_report(
        world, START, END, asset_code="GEN-1", category_code="HYDRAULIC"
    )
    assert mismatch["assets"] == []
    assert mismatch["totals"]["asset_count"] == 0
    assert mismatch["totals"]["downtime_percent"] is None

    with raises_code(NotFoundError, "asset_not_found"):
        maintenance_costs.maintenance_cost_report(world, START, END, asset_code="NOPE-1")
    with raises_code(NotFoundError, "category_not_found"):
        maintenance_costs.maintenance_cost_report(world, START, END, category_code="NOPE")


def test_adjacent_window_never_double_counts(world: Store) -> None:
    march = maintenance_costs.maintenance_cost_report(world, END, datetime(2026, 4, 1, tzinfo=UTC))
    # The pump overhaul started in February, so March sees none of it.
    assert march["totals"]["maintenance_cost_cents"] == 0
    assert march["totals"]["downtime_seconds"] == 0


def test_rows_flatten_and_refuse_foreign(world: Store) -> None:
    report = maintenance_costs.maintenance_cost_report(world, START, END)
    rows = maintenance_costs.maintenance_cost_rows(report)
    assert rows[0] == {
        "asset_code": "EXC-1",
        "category_code": "HYDRAULIC",
        "depot_code": "NORTH",
        "maintenance_orders": 1,
        "maintenance_cost_cents": 60000,
        "cost_per_meter_hour_cents": None,
        "downtime_days": 2.0,
        "downtime_percent": 7.14,
        "meter_hours": 0,
        "rental_revenue_cents": 30000,
        "net_cents": -30000,
        "cost_to_revenue_percent": 200.0,
        "repeat_failures": 0,
        "open_orders": 0,
        "committed_cents": 0,
    }
    with raises_code(ValidationError, "bad_report"):
        maintenance_costs.maintenance_cost_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        maintenance_costs.maintenance_cost_rows({})


def test_empty_store_and_read_only(store: Store) -> None:
    report = maintenance_costs.maintenance_cost_report(store, START, END)
    assert report["assets"] == []
    assert report["categories"] == []
    assert report["totals"]["maintenance_cost_cents"] == 0
    assert report["totals"]["cost_per_meter_hour_cents"] is None


def test_report_writes_nothing(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    maintenance_costs.maintenance_cost_report(world, START, END)
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "code"),
    [
        (datetime(2026, 2, 1), END, "bad_time"),
        ("2026-02-01T00:00:00", END, "bad_time"),
        ("2026-02-01T00:00:00.500Z", END, "bad_time"),
        (START + timedelta(microseconds=1), END, "bad_time"),
        (END, START, "bad_window"),
        (START, START, "bad_window"),
        (None, END, "bad_time"),
        (START, 20260301, "bad_time"),
    ],
)
def test_bad_windows_refused(world: Store, starts_at: Any, ends_at: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        maintenance_costs.maintenance_cost_report(world, starts_at, ends_at)


@pytest.mark.parametrize("repeat_days", [0, -1, 3651, True, "90", 1.5])
def test_bad_repeat_window_refused(world: Store, repeat_days: Any) -> None:
    with raises_code(ValidationError, "bad_int"):
        maintenance_costs.maintenance_cost_report(world, START, END, repeat_window_days=repeat_days)
