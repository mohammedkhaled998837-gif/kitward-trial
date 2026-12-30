"""Depot efficiency: exact output-per-input ratios against the fleet."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import (
    START,
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_reservation,
    insert_transfer,
    raises_code,
    stamp,
)
from kitward import depot_efficiency, depot_performance, reports
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

END = START + timedelta(days=10)


def _rental(
    store: Store,
    reservation_id: int,
    *,
    due_days: float,
    returned_days: float,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (
            reservation_id,
            stamp(START),
            stamp(START + timedelta(days=due_days)),
            stamp(START + timedelta(days=returned_days)),
            stamp(START),
        ),
    )
    return int(cursor.lastrowid or 0)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "WEST")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, category, replacement_cents=900_000)
    gen2 = insert_asset(store, "GEN-2", north, category, replacement_cents=1_400_000)
    drill = insert_asset(store, "DRILL-1", south, category, replacement_cents=120_000)
    saw = insert_asset(store, "SAW-1", south, category, replacement_cents=80_000)
    insert_asset(store, "OLD-1", east, category, replacement_cents=50_000, status="retired")

    # GEN-1 out for five days, back on time, billed 500.00.
    first = insert_reservation(
        store,
        customer,
        [(gen1, 10_000)],
        starts_at=stamp(START),
        ends_at=stamp(START + timedelta(days=5)),
        status="fulfilled",
        quoted_cents=50_000,
    )
    first_rental = _rental(store, first, due_days=5, returned_days=5)
    insert_charge(store, first_rental, "rental", 50_000, stamp(START + timedelta(days=1)))
    # A charge at the window end belongs to the next window.
    insert_charge(store, first_rental, "other", 12_345, stamp(END))

    # Cross-depot hire for two days, returned a day late; the odd cent
    # of its 100.01 charge goes to NORTH, the first line's depot.
    second = insert_reservation(
        store,
        customer,
        [(gen2, 10_000), (drill, 4_000)],
        starts_at=stamp(START),
        ends_at=stamp(START + timedelta(days=2)),
        status="fulfilled",
        quoted_cents=10_001,
    )
    second_rental = _rental(store, second, due_days=2, returned_days=3)
    insert_charge(store, second_rental, "rental", 10_001, stamp(START + timedelta(days=2)))

    # SAW-1 confirmed for one day; a nine-day draft never held it.
    insert_reservation(
        store,
        customer,
        [(saw, 2_500)],
        starts_at=stamp(START),
        ends_at=stamp(START + timedelta(days=1)),
        status="confirmed",
        quoted_cents=2_500,
    )
    insert_reservation(
        store,
        customer,
        [(saw, 2_500)],
        starts_at=stamp(START),
        ends_at=stamp(START + timedelta(days=9)),
        status="draft",
        quoted_cents=22_500,
    )

    # A rental with no lines: its charge cannot be split to a depot.
    orphan = insert_reservation(
        store,
        customer,
        [],
        starts_at=stamp(START),
        ends_at=stamp(START + timedelta(days=1)),
        status="fulfilled",
        quoted_cents=0,
    )
    orphan_rental = _rental(store, orphan, due_days=1, returned_days=1)
    insert_charge(store, orphan_rental, "other", 777, stamp(START + timedelta(days=1)))

    insert_maintenance_order(
        store,
        gen1,
        stamp(START + timedelta(days=6)),
        "done",
        5_501,
        ends_at=stamp(START + timedelta(days=7)),
    )
    insert_maintenance_order(
        store,
        drill,
        stamp(START + timedelta(days=6)),
        "done",
        1_000,
        ends_at=stamp(START + timedelta(days=7)),
    )
    # Scheduled work is an estimate, and last window's work is last window's.
    insert_maintenance_order(
        store,
        gen2,
        stamp(START + timedelta(days=6)),
        "scheduled",
        999,
        ends_at=stamp(START + timedelta(days=7)),
    )
    insert_maintenance_order(
        store,
        saw,
        stamp(START - timedelta(days=2)),
        "done",
        555,
        ends_at=stamp(START - timedelta(days=1)),
    )

    insert_transfer(
        store,
        saw,
        START + timedelta(days=3),
        START + timedelta(days=4),
        "received",
        from_depot_id=south,
        to_depot_id=north,
    )
    store.connection.execute(
        "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, "
        "fee_cents, created_at, completed_at) VALUES (?, 'delivery', 'Site', ?, "
        "'done', 0, ?, ?)",
        (
            first_rental,
            stamp(START + timedelta(days=1)),
            stamp(START),
            stamp(START + timedelta(days=1)),
        ),
    )
    return store


def _by_code(report: dict) -> dict:  # type: ignore[type-arg]
    return {row["depot_code"]: row for row in report["depots"]}


def test_efficiency_exact_figures(world: Store) -> None:
    before = audit_count(world)
    report = depot_efficiency.efficiency_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert report["window_seconds"] == 864_000
    assert [row["depot_code"] for row in report["depots"]] == [
        "NORTH",
        "SOUTH",
        "EAST",
        "WEST",
    ]
    assert report["depot_count"] == 4
    assert report["rated_count"] == 3
    assert report["unrated_count"] == 1
    rows = _by_code(report)

    north = rows["NORTH"]
    assert north["rank"] == 1
    assert north["band"] == "leading"
    assert north["efficiency_index"] == 229.17
    assert north["asset_count"] == 2
    assert north["rentable_asset_count"] == 2
    assert north["unrentable_asset_count"] == 0
    assert north["replacement_cents"] == 2_300_000
    assert north["booked_days"] == 7.0
    assert north["capacity_days"] == 20.0
    assert north["idle_days"] == 13.0
    assert north["utilization_percent"] == 35.0
    assert north["idle_percent"] == 65.0
    assert north["revenue_cents"] == 55_001
    assert north["maintenance_cost_cents"] == 5_501
    assert north["profit_cents"] == 49_500
    assert north["revenue_per_asset_cents"] == 27_500.5
    assert north["profit_per_asset_cents"] == 24_750.0
    assert north["revenue_per_capacity_day_cents"] == 2_750.05
    assert north["profit_per_capacity_day_cents"] == 2_475.0
    assert north["revenue_per_booked_day_cents"] == 7_857.29
    assert north["profit_per_booked_day_cents"] == 7_071.43
    assert north["maintenance_per_booked_day_cents"] == 785.86
    assert north["capital_turnover_percent"] == 2.39
    assert north["profit_on_capital_percent"] == 2.15
    assert north["maintenance_cost_ratio_percent"] == 10.0
    assert north["asset_share_percent"] == 40.0
    assert north["booked_share_percent"] == 70.0
    assert north["capital_share_percent"] == 90.2
    assert north["revenue_share_percent"] == 91.67
    assert north["profit_share_percent"] == 92.52
    assert north["due_lines"] == 2
    assert north["overdue_lines"] == 1
    assert north["overdue_rate_percent"] == 50.0
    assert north["checkouts"] == 2
    assert north["returns"] == 2
    assert north["maintenance_orders_done"] == 1
    assert north["transfers_in"] == 1
    assert north["transfers_out"] == 0
    assert north["deliveries_done"] == 1
    assert north["reasons"] == ["idle_majority", "revenue_efficiency_above_fleet"]

    south = rows["SOUTH"]
    assert south["rank"] == 2
    assert south["band"] == "lagging"
    assert south["efficiency_index"] == 20.83
    assert south["replacement_cents"] == 200_000
    assert south["booked_days"] == 3.0
    assert south["idle_days"] == 17.0
    assert south["utilization_percent"] == 15.0
    assert south["revenue_cents"] == 5_000
    assert south["profit_cents"] == 4_000
    assert south["revenue_per_capacity_day_cents"] == 250.0
    assert south["revenue_per_booked_day_cents"] == 1_666.67
    assert south["maintenance_per_booked_day_cents"] == 333.33
    assert south["capital_turnover_percent"] == 2.5
    assert south["profit_on_capital_percent"] == 2.0
    assert south["maintenance_cost_ratio_percent"] == 20.0
    assert south["capital_share_percent"] == 7.84
    assert south["revenue_share_percent"] == 8.33
    assert south["profit_share_percent"] == 7.48
    assert south["overdue_rate_percent"] == 100.0
    assert south["checkouts"] == 1
    assert south["returns"] == 1
    assert south["transfers_out"] == 1
    assert south["deliveries_done"] == 0
    assert south["reasons"] == [
        "idle_majority",
        "revenue_efficiency_below_fleet",
        "maintenance_heavy",
        "overdue_above_fleet",
    ]

    east = rows["EAST"]
    assert east["rank"] == 3
    assert east["band"] == "lagging"
    assert east["efficiency_index"] == 0.0
    assert east["active"] is False
    assert east["rentable_asset_count"] == 0
    assert east["unrentable_asset_count"] == 1
    assert east["idle_percent"] == 100.0
    assert east["revenue_per_booked_day_cents"] is None
    assert east["maintenance_cost_ratio_percent"] is None
    assert east["capital_turnover_percent"] == 0.0
    assert east["reasons"] == [
        "inactive",
        "no_bookings",
        "idle_majority",
        "unrentable_assets",
        "revenue_efficiency_below_fleet",
    ]

    west = rows["WEST"]
    assert west["rank"] is None
    assert west["band"] == "unrated"
    assert west["efficiency_index"] is None
    assert west["capacity_seconds"] == 0
    assert west["utilization_percent"] is None
    assert west["revenue_per_asset_cents"] is None
    assert west["capital_turnover_percent"] is None
    assert west["reasons"] == ["no_assets"]


def test_totals_reconcile_with_scorecard(world: Store) -> None:
    report = depot_efficiency.efficiency_report(world, START, END)
    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["rentable_asset_count"] == 4
    assert totals["unrentable_asset_count"] == 1
    assert totals["replacement_cents"] == 2_550_000
    assert totals["booked_days"] == 10.0
    assert totals["capacity_days"] == 50.0
    assert totals["idle_days"] == 40.0
    assert totals["window_days"] == 10.0
    assert totals["utilization_percent"] == 20.0
    assert totals["revenue_cents"] == 60_001
    assert totals["maintenance_cost_cents"] == 6_501
    assert totals["profit_cents"] == 53_500
    assert totals["revenue_per_capacity_day_cents"] == 1_200.02
    assert totals["revenue_per_booked_day_cents"] == 6_000.1
    assert totals["profit_per_asset_cents"] == 10_700.0
    assert totals["capital_turnover_percent"] == 2.35
    assert totals["maintenance_cost_ratio_percent"] == 10.83
    assert totals["due_lines"] == 3
    assert totals["overdue_lines"] == 2
    assert totals["overdue_rate_percent"] == 66.67
    assert totals["checkouts"] == 3
    assert totals["transfers_in"] == totals["transfers_out"] == 1

    assert report["unattributed"] == {
        "revenue_cents": 777,
        "maintenance_cost_cents": 0,
        "profit_cents": 777,
    }
    assert report["reconciled_totals"] == {
        "revenue_cents": 60_778,
        "maintenance_cost_cents": 6_501,
        "profit_cents": 54_277,
    }
    scorecard = depot_performance.depot_scorecard(world, START, END)
    for key in ("revenue_cents", "maintenance_cost_cents", "profit_cents"):
        assert report["reconciled_totals"][key] == scorecard["totals"][key]
    assert reports.revenue(world, START, END)["total_cents"] == 60_778


def test_limit_caps_list_not_totals(world: Store) -> None:
    report = depot_efficiency.efficiency_report(world, START, END, limit=2)
    assert [row["depot_code"] for row in report["depots"]] == ["NORTH", "SOUTH"]
    assert report["depot_count"] == 4
    assert report["totals"]["revenue_cents"] == 60_001


def test_single_depot_keeps_rank(world: Store) -> None:
    single = depot_efficiency.depot_efficiency(world, "SOUTH", START, END)
    assert single["depot"]["depot_code"] == "SOUTH"
    assert single["depot"]["rank"] == 2
    assert single["depot"]["efficiency_index"] == 20.83
    assert single["totals"]["revenue_cents"] == 60_001
    with raises_code(NotFoundError, "depot_not_found"):
        depot_efficiency.depot_efficiency(world, "NOWHERE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_efficiency.depot_efficiency(world, "unattributed", START, END)
    with raises_code(ValidationError, "bad_code"):
        depot_efficiency.depot_efficiency(world, "not a code!", START, END)


def test_rows_flatten_and_refuse_foreign(world: Store) -> None:
    report = depot_efficiency.efficiency_report(world, START, END)
    rows = depot_efficiency.efficiency_rows(report)
    assert [row["depot_code"] for row in rows] == ["NORTH", "SOUTH", "EAST", "WEST"]
    assert rows[0]["reasons"] == "idle_majority;revenue_efficiency_above_fleet"
    assert rows[3]["rank"] is None
    with raises_code(ValidationError, "bad_report"):
        depot_efficiency.efficiency_rows({"depots": [{"depot_code": "NORTH"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_efficiency.efficiency_rows({})


def test_offset_text_equivalent(world: Store) -> None:
    by_text = depot_efficiency.efficiency_report(
        world, "2026-02-02T11:00:00+02:00", "2026-02-12T11:00:00+02:00"
    )
    by_moment = depot_efficiency.efficiency_report(world, START, END)
    assert by_text == by_moment


def _simple_depot(store: Store, code: str, revenue: int, maintenance: int = 0) -> None:
    depot = insert_depot(store, code)
    category = insert_category(store, f"CAT-{code}")
    customer = insert_customer(store, f"CUST-{code}")
    asset = insert_asset(store, f"ASSET-{code}", depot, category, replacement_cents=100_000)
    reservation = insert_reservation(
        store,
        customer,
        [(asset, 10_000)],
        starts_at=stamp(START),
        ends_at=stamp(START + timedelta(days=1)),
        status="fulfilled",
        quoted_cents=revenue,
    )
    rental = _rental(store, reservation, due_days=1, returned_days=1)
    if revenue:
        insert_charge(store, rental, "rental", revenue, stamp(START + timedelta(days=1)))
    if maintenance:
        insert_maintenance_order(
            store,
            asset,
            stamp(START + timedelta(days=2)),
            "done",
            maintenance,
            ends_at=stamp(START + timedelta(days=3)),
        )


def test_band_boundaries_are_exact(store: Store) -> None:
    # Equal capacity: 1100 and 900 over a fleet rate of 100/day are
    # indices of exactly 110 and 90.
    _simple_depot(store, "AAA", 1_100)
    _simple_depot(store, "BBB", 900)
    rows = _by_code(depot_efficiency.efficiency_report(store, START, END))
    assert rows["AAA"]["efficiency_index"] == 110.0
    assert rows["AAA"]["band"] == "leading"
    assert rows["BBB"]["efficiency_index"] == 90.0
    assert rows["BBB"]["band"] == "efficient"


def test_rank_tie_breaks_on_profit_then_code(store: Store) -> None:
    # Same revenue per capacity day everywhere: profit per asset decides
    # before the code does, and the code decides the remaining tie.
    _simple_depot(store, "AAA", 1_000, maintenance=500)
    _simple_depot(store, "ZZZ", 1_000)
    _simple_depot(store, "MMM", 1_000)
    report = depot_efficiency.efficiency_report(store, START, END)
    assert [row["depot_code"] for row in report["depots"]] == ["MMM", "ZZZ", "AAA"]
    assert [row["rank"] for row in report["depots"]] == [1, 2, 3]


def test_no_fleet_revenue_is_unrated_but_ranked(store: Store) -> None:
    _simple_depot(store, "AAA", 0, maintenance=1_000)
    report = depot_efficiency.efficiency_report(store, START, END)
    row = report["depots"][0]
    assert row["rank"] == 1
    assert row["band"] == "unrated"
    assert row["efficiency_index"] is None
    assert row["profit_cents"] == -1_000
    assert row["profit_on_capital_percent"] == -1.0
    assert row["maintenance_cost_ratio_percent"] is None
    assert "loss_making" in row["reasons"]
    assert report["totals"]["revenue_per_capacity_day_cents"] == 0.0


def test_empty_store(store: Store) -> None:
    report = depot_efficiency.efficiency_report(store, START, END)
    assert report["depots"] == []
    assert report["depot_count"] == 0
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"]["revenue_per_capacity_day_cents"] is None
    assert report["unattributed"]["revenue_cents"] == 0
    assert report["reconciled_totals"]["profit_cents"] == 0


def test_validation_matrix(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        depot_efficiency.efficiency_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_efficiency.efficiency_report(world, START, START)
    naive = datetime(2026, 2, 2, 9, 0)
    with raises_code(ValidationError, "bad_time"):
        depot_efficiency.efficiency_report(world, naive, END)
    fractional = START + timedelta(microseconds=1)
    with raises_code(ValidationError, "bad_time"):
        depot_efficiency.efficiency_report(world, fractional, END)
    with raises_code(ValidationError, "bad_time"):
        depot_efficiency.efficiency_report(world, "2026-02-02T09:00:00.500Z", END)
    for bad_limit in (0, -1, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            depot_efficiency.efficiency_report(world, START, END, limit=bad_limit)
    # Absurd digit counts are refused without rendering the value.
    with raises_code(ValidationError, "bad_int"):
        depot_efficiency.efficiency_report(world, START, END, limit=10**5000)
    aware = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)
    assert depot_efficiency.efficiency_report(world, aware, END)["depot_count"] == 4
