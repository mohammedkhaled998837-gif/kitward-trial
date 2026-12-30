"""Depot load balance: exact busy time against fair capacity share."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    START,
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_reservation,
    raises_code,
    stamp,
)
from kitward import depot_load_balance
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

END = START + timedelta(days=10)
DAY = 86_400


def _book(
    store: Store,
    customer: int,
    asset: int,
    start_day: float,
    end_day: float,
    *,
    status: str = "confirmed",
) -> None:
    insert_reservation(
        store,
        customer,
        [(asset, 10_000)],
        starts_at=stamp(START + timedelta(days=start_day)),
        ends_at=stamp(START + timedelta(days=end_day)),
        status=status,
        quoted_cents=10_000,
    )


def _maintain(
    store: Store, asset: int, start_day: float, end_day: float, status: str = "done"
) -> None:
    insert_maintenance_order(
        store,
        asset,
        stamp(START + timedelta(days=start_day)),
        status,
        5_000,
        ends_at=stamp(START + timedelta(days=end_day)),
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    drill = insert_asset(store, "DRILL-1", south, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    insert_asset(store, "OLD-1", east, power, status="retired")

    # NORTH: GEN-1 booked 8 days with a maintenance day inside the
    # booking (union, not sum); GEN-2 booked 4 days, an overlapping
    # second booking merges away, plus 2 maintenance days clear of it.
    _book(store, customer, gen1, 0, 8)
    _maintain(store, gen1, 0, 1)
    _book(store, customer, gen2, 0, 4)
    _book(store, customer, gen2, 1, 3)
    _maintain(store, gen2, 6, 8)
    # SOUTH: DRILL-1 booked 2 days; SAW-1 booked 1, maintained 1.
    _book(store, customer, drill, 0, 2)
    _book(store, customer, saw, 3, 4)
    _maintain(store, saw, 5, 6, status="scheduled")
    # Never held an asset: draft, cancelled, cancelled maintenance.
    _book(store, customer, saw, 0, 9, status="draft")
    _book(store, customer, gen1, 8, 10, status="cancelled")
    _maintain(store, drill, 2, 5, status="cancelled")
    return store


def _by_code(report: dict) -> dict:
    return {entry["depot_code"]: entry for entry in report["depots"]}


def test_load_balance_exact(world: Store) -> None:
    before = audit_count(world)
    report = depot_load_balance.load_balance_report(world, START, END)
    assert audit_count(world) == before  # read-only
    depots = _by_code(report)
    assert [entry["depot_code"] for entry in report["depots"]] == [
        "NORTH",
        "SOUTH",
        "EAST",
        "WEST",
    ]

    north = depots["NORTH"]
    assert north["rank"] == 1
    assert north["band"] == "overloaded"
    assert north["rentable_asset_count"] == 2
    assert north["capacity_seconds"] == 20 * DAY
    assert north["booked_seconds"] == 12 * DAY
    assert north["maintenance_seconds"] == 3 * DAY
    assert north["busy_seconds"] == 14 * DAY  # union, overlap counted once
    assert north["idle_seconds"] == 6 * DAY
    assert north["utilization_percent"] == 60.0
    assert north["busy_percent"] == 70.0
    assert north["capacity_share_percent"] == 50.0
    assert north["load_share_percent"] == 77.78
    assert north["load_index"] == 155.56
    assert north["fair_busy_days"] == 9.0
    assert north["excess_busy_days"] == 5.0
    assert north["deviation_percent"] == 55.56
    assert north["demand_lines"] == 3
    assert north["maintenance_orders"] == 2
    assert north["peak_concurrent_booked"] == 2
    assert north["reasons"] == ["overloaded", "peak_at_capacity"]

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert south["band"] == "underloaded"
    assert south["booked_seconds"] == 3 * DAY
    assert south["maintenance_seconds"] == 1 * DAY
    assert south["busy_seconds"] == 4 * DAY
    assert south["utilization_percent"] == 15.0
    assert south["busy_percent"] == 20.0
    assert south["load_share_percent"] == 22.22
    assert south["load_index"] == 44.44
    assert south["fair_busy_days"] == 9.0
    assert south["excess_busy_days"] == -5.0
    assert south["deviation_percent"] == -55.56
    assert south["peak_concurrent_booked"] == 1
    # Maintenance is exactly a quarter of busy time: not heavy.
    assert south["reasons"] == ["underloaded"]

    east = depots["EAST"]
    assert east["rank"] is None
    assert east["band"] == "unrated"
    assert east["load_index"] is None
    assert east["unrentable_asset_count"] == 1
    assert east["reasons"] == ["inactive", "no_capacity"]
    assert depots["WEST"]["reasons"] == ["no_capacity"]

    balance = report["balance"]
    assert balance["verdict"] == "imbalanced"
    assert balance["rated_depot_count"] == 2
    assert balance["imbalance_percent"] == 27.78
    assert balance["shift_busy_days"] == 5.0
    assert balance["median_load_index"] == 100.0
    assert balance["max_load_index"] == 155.56
    assert balance["min_load_index"] == 44.44
    assert balance["spread_points"] == 111.11
    assert balance["most_loaded_depot"] == "NORTH"
    assert balance["least_loaded_depot"] == "SOUTH"
    assert balance["coefficient_of_variation_percent"] == 55.56
    assert balance["gini_percent"] == 27.78
    assert balance["overloaded_count"] == 1
    assert balance["balanced_count"] == 0
    assert balance["underloaded_count"] == 1

    totals = report["totals"]
    assert totals["depot_count"] == 4
    assert totals["rated_depot_count"] == 2
    assert totals["rentable_asset_count"] == 4
    assert totals["unrentable_asset_count"] == 1
    assert totals["capacity_seconds"] == 40 * DAY
    assert totals["booked_seconds"] == 15 * DAY
    assert totals["maintenance_seconds"] == 4 * DAY
    assert totals["busy_seconds"] == 18 * DAY
    assert totals["idle_seconds"] == 22 * DAY
    assert totals["utilization_percent"] == 37.5
    assert totals["busy_percent"] == 45.0
    assert totals["demand_lines"] == 5
    assert totals["reservations"] == 5
    assert totals["maintenance_orders"] == 3
    assert totals["peak_concurrent_booked"] == 3

    categories = {row["category_code"]: row for row in report["by_category"]}
    power = categories["POWER"]
    assert power["capacity_seconds"] == 30 * DAY
    assert power["booked_seconds"] == 14 * DAY
    assert power["maintenance_seconds"] == 3 * DAY
    assert power["busy_seconds"] == 16 * DAY
    assert power["utilization_percent"] == 46.67
    assert power["busy_percent"] == 53.33
    assert power["load_share_percent"] == 88.89
    lift = categories["LIFT"]
    assert lift["capacity_seconds"] == 10 * DAY
    assert lift["busy_seconds"] == 2 * DAY
    assert lift["load_share_percent"] == 11.11


def test_limit_category_filter_and_single(world: Store) -> None:
    limited = depot_load_balance.load_balance_report(world, START, END, limit=1)
    assert [entry["depot_code"] for entry in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["busy_seconds"] == 18 * DAY
    assert limited["balance"]["imbalance_percent"] == 27.78

    lift = depot_load_balance.load_balance_report(world, START, END, category_code="LIFT")
    depots = _by_code(lift)
    assert depots["SOUTH"]["capacity_seconds"] == 10 * DAY
    assert depots["SOUTH"]["load_index"] == 100.0
    assert depots["SOUTH"]["band"] == "balanced"
    assert depots["NORTH"]["band"] == "unrated"
    assert lift["balance"]["verdict"] == "balanced"
    assert lift["balance"]["imbalance_percent"] == 0.0
    assert [row["category_code"] for row in lift["by_category"]] == ["LIFT"]
    assert lift["category_code"] == "LIFT"

    single = depot_load_balance.depot_load_balance(world, "SOUTH", START, END)
    assert single["rank"] == 2
    assert single["load_index"] == 44.44
    assert single["verdict"] == "imbalanced"
    assert single["imbalance_percent"] == 27.78
    with raises_code(NotFoundError, "depot_not_found"):
        depot_load_balance.depot_load_balance(world, "NOWHERE", START, END)
    with raises_code(ValidationError, "bad_code"):
        depot_load_balance.depot_load_balance(world, "bad code!", START, END)


def test_rows_and_foreign_report(world: Store) -> None:
    report = depot_load_balance.load_balance_report(world, START, END)
    rows = depot_load_balance.load_balance_rows(report)
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["load_index"] == 155.56
    assert rows[0]["reasons"] == "overloaded,peak_at_capacity"
    assert rows[2]["reasons"] == "inactive,no_capacity"
    with raises_code(ValidationError, "bad_report"):
        depot_load_balance.load_balance_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_load_balance.load_balance_rows({})


def test_mid_window_registration_and_future_asset(store: Store) -> None:
    depot = insert_depot(store, "ONLY")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    asset = insert_asset(store, "GEN-1", depot, category)
    future = insert_asset(store, "GEN-2", depot, category)
    store.connection.execute(
        "UPDATE assets SET created_at = ? WHERE id = ?",
        (stamp(START + timedelta(days=5)), asset),
    )
    store.connection.execute(
        "UPDATE assets SET created_at = ? WHERE id = ?",
        (stamp(END + timedelta(days=1)), future),
    )
    _book(store, customer, asset, 0, 10)
    report = depot_load_balance.load_balance_report(store, START, END)
    entry = report["depots"][0]
    assert entry["capacity_seconds"] == 5 * DAY
    assert entry["booked_seconds"] == 5 * DAY  # clipped at registration
    assert entry["busy_percent"] == 100.0
    assert entry["load_index"] == 100.0
    assert report["totals"]["excluded_not_in_service"] == 1
    assert report["balance"]["verdict"] == "balanced"


def test_no_load_and_empty_store(store: Store) -> None:
    empty = depot_load_balance.load_balance_report(store, START, END)
    assert empty["depots"] == []
    assert empty["balance"]["verdict"] == "no_load"
    assert empty["balance"]["imbalance_percent"] is None
    assert empty["totals"]["busy_seconds"] == 0
    assert empty["totals"]["utilization_percent"] is None

    depot = insert_depot(store, "QUIET")
    category = insert_category(store, "POWER")
    insert_asset(store, "GEN-1", depot, category)
    report = depot_load_balance.load_balance_report(store, START, END)
    entry = report["depots"][0]
    assert entry["band"] == "unrated"
    assert entry["load_index"] is None
    assert entry["busy_percent"] == 0.0
    assert entry["reasons"] == ["no_load"]
    assert report["balance"]["verdict"] == "no_load"
    assert report["balance"]["shift_busy_days"] == 0.0


def test_offset_text_equivalence(world: Store) -> None:
    by_text = depot_load_balance.load_balance_report(
        world, "2026-02-02T11:00:00+02:00", "2026-02-12T11:00:00+02:00"
    )
    by_moment = depot_load_balance.load_balance_report(world, START, END)
    assert by_text == by_moment


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        depot_load_balance.load_balance_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_load_balance.load_balance_report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        depot_load_balance.load_balance_report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        depot_load_balance.load_balance_report(world, START.replace(microsecond=1), END)
    with raises_code(ValidationError, "bad_time"):
        depot_load_balance.load_balance_report(world, START.replace(tzinfo=None), END)
    with raises_code(ValidationError, "bad_time"):
        depot_load_balance.load_balance_report(world, START.replace(tzinfo=_Offsetless()), END)
    with raises_code(ValidationError, "bad_time"):
        depot_load_balance.load_balance_report(world, "2026-02-02T09:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        depot_load_balance.load_balance_report(world, 10**5000, END)  # type: ignore[arg-type]
    for limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            depot_load_balance.load_balance_report(
                world,
                START,
                END,
                limit=limit,  # type: ignore[arg-type]
            )
    with raises_code(NotFoundError, "category_not_found"):
        depot_load_balance.load_balance_report(world, START, END, category_code="NOPE")
    with raises_code(ValidationError, "bad_code"):
        depot_load_balance.load_balance_report(world, START, END, category_code="bad code!")
    # Aware non-UTC datetimes normalise to the same window.
    shifted = START.astimezone(timezone(timedelta(hours=2)))
    report = depot_load_balance.load_balance_report(
        world, shifted, END.astimezone(timezone(timedelta(hours=2)))
    )
    assert report["totals"]["busy_seconds"] == 18 * DAY
