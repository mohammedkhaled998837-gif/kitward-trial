"""Depot throughput: exact counter work, flow balance and backlog."""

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
    insert_transfer,
    raises_code,
    stamp,
)
from kitward import depot_throughput
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

END = START + timedelta(days=10)


def _rental(
    store: Store,
    reservation_id: int,
    *,
    checkout_days: float,
    due_days: float,
    returned_days: float | None,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (
            reservation_id,
            stamp(START + timedelta(days=checkout_days)),
            stamp(START + timedelta(days=due_days)),
            stamp(START + timedelta(days=returned_days)) if returned_days is not None else None,
            "returned" if returned_days is not None else "out",
            stamp(START + timedelta(days=checkout_days)),
        ),
    )
    return int(cursor.lastrowid or 0)


def _reservation(
    store: Store,
    customer: int,
    lines: list[tuple[int, int]],
    *,
    created_days: float,
    start_days: float,
    status: str = "fulfilled",
) -> int:
    reservation_id = insert_reservation(
        store,
        customer,
        lines,
        starts_at=stamp(START + timedelta(days=start_days)),
        ends_at=stamp(START + timedelta(days=start_days + 2)),
        status=status,
        quoted_cents=10_000,
    )
    store.connection.execute(
        "UPDATE reservations SET created_at = ? WHERE id = ?",
        (stamp(START + timedelta(days=created_days)), reservation_id),
    )
    return reservation_id


def _job(
    store: Store,
    rental_id: int,
    kind: str,
    *,
    scheduled_days: float,
    status: str,
    completed_days: float | None,
) -> None:
    store.connection.execute(
        "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, "
        "fee_cents, created_at, completed_at) VALUES (?, ?, 'Site', ?, ?, 0, ?, ?)",
        (
            rental_id,
            kind,
            stamp(START + timedelta(days=scheduled_days)),
            status,
            stamp(START),
            stamp(START + timedelta(days=completed_days)) if completed_days is not None else None,
        ),
    )


def _inspection(store: Store, asset_id: int, result: str, days: float) -> None:
    store.connection.execute(
        "INSERT INTO inspections(asset_id, result, damage_cents, created_at) VALUES (?, ?, 0, ?)",
        (asset_id, result, stamp(START + timedelta(days=days))),
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "WEST")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, category)
    gen2 = insert_asset(store, "GEN-2", north, category)
    drill = insert_asset(store, "DRILL-1", south, category)
    saw = insert_asset(store, "SAW-1", south, category)
    insert_asset(store, "OLD-1", east, category, status="retired")

    # GEN-1 out five days, back on its due day.
    first = _reservation(store, customer, [(gen1, 10_000)], created_days=-3, start_days=0)
    first_rental = _rental(store, first, checkout_days=0, due_days=5, returned_days=5)
    # Cross-depot hire, back a day late; it counts in both depots.
    second = _reservation(
        store,
        customer,
        [(gen2, 10_000), (drill, 4_000)],
        created_days=-2,
        start_days=0,
    )
    second_rental = _rental(store, second, checkout_days=0, due_days=2, returned_days=3)
    # SAW-1 out on day 1, back on its due day.
    third = _reservation(store, customer, [(saw, 2_500)], created_days=-1, start_days=1)
    _rental(store, third, checkout_days=1, due_days=3, returned_days=3)
    # GEN-2 again on day 8, still out and overdue at the window end.
    fourth = _reservation(store, customer, [(gen2, 10_000)], created_days=7, start_days=8)
    fourth_rental = _rental(store, fourth, checkout_days=8, due_days=9, returned_days=None)
    # Future confirmed and draft bookings move nothing in the window.
    _reservation(
        store,
        customer,
        [(gen1, 10_000), (saw, 2_500)],
        created_days=2,
        start_days=12,
        status="confirmed",
    )
    _reservation(
        store,
        customer,
        [(gen1, 10_000)],
        created_days=2,
        start_days=12,
        status="draft",
    )

    _job(store, first_rental, "delivery", scheduled_days=1, status="done", completed_days=1)
    _job(store, first_rental, "collection", scheduled_days=5, status="done", completed_days=5)
    _job(store, second_rental, "delivery", scheduled_days=0, status="done", completed_days=0)
    _job(store, second_rental, "delivery", scheduled_days=1, status="failed", completed_days=None)
    _job(
        store, fourth_rental, "collection", scheduled_days=9, status="en_route", completed_days=None
    )

    insert_maintenance_order(
        store,
        gen1,
        stamp(START + timedelta(days=6)),
        "done",
        5_000,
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
    # Open work due before the end is backlog; the done orders are not.
    insert_maintenance_order(
        store,
        gen2,
        stamp(START + timedelta(days=9)),
        "scheduled",
        900,
        ends_at=stamp(START + timedelta(days=11)),
    )
    insert_maintenance_order(
        store,
        saw,
        stamp(START + timedelta(days=9)),
        "in_progress",
        700,
        ends_at=stamp(START + timedelta(days=11)),
    )
    for order in store.fetch_all(
        "SELECT id FROM maintenance_orders WHERE status IN ('scheduled', 'in_progress')"
    ):
        store.connection.execute(
            "UPDATE maintenance_orders SET created_at = ? WHERE id = ?",
            (stamp(START + timedelta(days=8)), order["id"]),
        )

    _inspection(store, gen1, "pass", 5)
    _inspection(store, drill, "fail", 3)
    _inspection(store, saw, "pass", -1)  # last window's inspection

    insert_transfer(
        store,
        saw,
        START + timedelta(days=3),
        START + timedelta(days=4),
        "received",
        from_depot_id=south,
        to_depot_id=north,
    )
    insert_transfer(
        store,
        gen1,
        START + timedelta(days=9),
        START + timedelta(days=11),
        "in_transit",
        from_depot_id=north,
        to_depot_id=south,
    )
    # A transfer starting at the window end belongs to the next window.
    insert_transfer(
        store,
        drill,
        END,
        END + timedelta(days=1),
        "received",
        from_depot_id=south,
        to_depot_id=north,
    )
    return store


def _by_code(report: dict) -> dict:  # type: ignore[type-arg]
    return {row["depot_code"]: row for row in report["depots"]}


def test_throughput_exact_figures(world: Store) -> None:
    before = audit_count(world)
    report = depot_throughput.throughput_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert report["window_seconds"] == 864_000
    assert report["window_days"] == 10.0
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
    assert north["band"] == "busy"
    assert north["throughput_index"] == 144.74
    assert north["asset_count"] == 2
    assert north["rentable_asset_count"] == 2
    assert north["checkouts"] == 3
    assert north["checkout_lines"] == 3
    assert north["returns"] == 2
    assert north["return_lines"] == 2
    assert north["late_returns"] == 1
    assert north["on_time_returns"] == 1
    assert north["deliveries_done"] == 2
    assert north["collections_done"] == 1
    assert north["maintenance_done"] == 1
    assert north["inspections"] == 1
    assert north["inspections_pass"] == 1
    assert north["inspections_fail"] == 0
    assert north["transfers_in"] == 1
    assert north["transfers_out"] == 0
    assert north["counter_movements"] == 11
    assert north["movement_share_percent"] == 57.89
    assert north["movements_per_day"] == 1.1
    assert north["checkouts_per_day"] == 0.3
    assert north["returns_per_day"] == 0.2
    assert north["movements_per_asset"] == 5.5
    assert north["movements_per_rentable_asset"] == 5.5
    assert north["returns_per_checkout_percent"] == 66.67
    assert north["late_return_rate_percent"] == 50.0
    assert north["inspection_pass_rate_percent"] == 100.0
    assert north["net_asset_flow"] == 0
    assert north["returned_rentals_measured"] == 2
    assert north["average_hire_days"] == 4.0
    assert north["median_hire_days"] == 4.0
    assert north["shortest_hire_days"] == 3.0
    assert north["longest_hire_days"] == 5.0
    assert north["rentals_out_at_end"] == 1
    assert north["out_lines_at_end"] == 1
    assert north["overdue_out_at_end"] == 1
    assert north["maintenance_open_at_end"] == 1
    assert north["backlog_items"] == 2
    assert north["reasons"] == ["throughput_above_fleet", "backlog_present"]

    south = rows["SOUTH"]
    assert south["rank"] == 2
    assert south["band"] == "steady"
    assert south["throughput_index"] == 105.26
    assert south["checkouts"] == 2
    assert south["checkout_lines"] == 2
    assert south["returns"] == 2
    assert south["return_lines"] == 2
    assert south["deliveries_done"] == 1
    assert south["collections_done"] == 0
    assert south["maintenance_done"] == 1
    assert south["inspections"] == 1
    assert south["inspections_fail"] == 1
    assert south["transfers_in"] == 0
    assert south["transfers_out"] == 1
    assert south["counter_movements"] == 8
    assert south["movement_share_percent"] == 42.11
    assert south["movements_per_day"] == 0.8
    assert south["movements_per_asset"] == 4.0
    assert south["returns_per_checkout_percent"] == 100.0
    assert south["late_return_rate_percent"] == 50.0
    assert south["inspection_pass_rate_percent"] == 0.0
    assert south["net_asset_flow"] == -1
    assert south["average_hire_days"] == 2.5
    assert south["median_hire_days"] == 2.5
    assert south["rentals_out_at_end"] == 0
    assert south["maintenance_open_at_end"] == 1
    assert south["backlog_items"] == 1
    assert south["reasons"] == ["net_outflow", "backlog_present"]

    east = rows["EAST"]
    assert east["rank"] == 3
    assert east["band"] == "idle"
    assert east["throughput_index"] == 0.0
    assert east["active"] is False
    assert east["rentable_asset_count"] == 0
    assert east["unrentable_asset_count"] == 1
    assert east["counter_movements"] == 0
    assert east["movements_per_asset"] == 0.0
    assert east["movements_per_rentable_asset"] is None
    assert east["returns_per_checkout_percent"] is None
    assert east["late_return_rate_percent"] is None
    assert east["average_hire_days"] is None
    assert east["reasons"] == [
        "inactive",
        "no_movements",
        "throughput_below_fleet",
        "unrentable_assets",
    ]

    west = rows["WEST"]
    assert west["rank"] is None
    assert west["band"] == "unrated"
    assert west["throughput_index"] is None
    assert west["movements_per_asset"] is None
    assert west["reasons"] == ["no_assets", "no_movements"]


def test_totals_attributed_beside_distinct(world: Store) -> None:
    totals = depot_throughput.throughput_report(world, START, END)["totals"]
    assert totals["asset_count"] == 5
    assert totals["rentable_asset_count"] == 4
    assert totals["unrentable_asset_count"] == 1
    # Attributed sums: the cross-depot hire and its delivery count in
    # both depots, so these sit above the distinct counts below.
    assert totals["checkouts"] == 5
    assert totals["checkout_lines"] == 5
    assert totals["returns"] == 4
    assert totals["return_lines"] == 4
    assert totals["late_returns"] == 2
    assert totals["on_time_returns"] == 2
    assert totals["deliveries_done"] == 3
    assert totals["collections_done"] == 1
    assert totals["maintenance_done"] == 2
    assert totals["inspections"] == 2
    assert totals["transfers_in"] == 1
    assert totals["transfers_out"] == 1
    assert totals["counter_movements"] == 19
    assert totals["movements_per_day"] == 1.9
    assert totals["movements_per_asset"] == 3.8
    assert totals["movements_per_rentable_asset"] == 4.75
    assert totals["returns_per_checkout_percent"] == 80.0
    assert totals["late_return_rate_percent"] == 50.0
    assert totals["inspection_pass_rate_percent"] == 50.0
    assert totals["net_asset_flow"] == -1
    # Durations and the distinct counts count each hire once.
    assert totals["returned_rentals_measured"] == 3
    assert totals["average_hire_days"] == 3.33
    assert totals["median_hire_days"] == 3.0
    assert totals["distinct_checkouts"] == 4
    assert totals["distinct_returns"] == 3
    assert totals["distinct_late_returns"] == 1
    assert totals["distinct_deliveries_done"] == 2
    assert totals["distinct_collections_done"] == 1
    assert totals["rentals_out_at_end"] == 1
    assert totals["backlog_items"] == 3


def test_filter_and_limit_keep_totals(world: Store) -> None:
    filtered = depot_throughput.throughput_report(world, START, END, depot_code="SOUTH")
    assert [row["depot_code"] for row in filtered["depots"]] == ["SOUTH"]
    assert filtered["depots"][0]["rank"] == 2
    assert filtered["depot_count"] == 4
    assert filtered["totals"]["counter_movements"] == 19
    limited = depot_throughput.throughput_report(world, START, END, limit=2)
    assert [row["depot_code"] for row in limited["depots"]] == ["NORTH", "SOUTH"]
    assert limited["totals"]["counter_movements"] == 19
    with raises_code(NotFoundError, "depot_not_found"):
        depot_throughput.throughput_report(world, START, END, depot_code="NOWHERE")
    with raises_code(ValidationError, "bad_code"):
        depot_throughput.throughput_report(world, START, END, depot_code="not a code!")


def test_single_depot_keeps_rank(world: Store) -> None:
    single = depot_throughput.depot_throughput(world, "SOUTH", START, END)
    assert single["depot"]["depot_code"] == "SOUTH"
    assert single["depot"]["rank"] == 2
    assert single["depot"]["throughput_index"] == 105.26
    assert single["totals"]["counter_movements"] == 19
    with raises_code(NotFoundError, "depot_not_found"):
        depot_throughput.depot_throughput(world, "NOWHERE", START, END)
    with raises_code(ValidationError, "bad_code"):
        depot_throughput.depot_throughput(world, "not a code!", START, END)


def test_rows_flatten_and_refuse_foreign(world: Store) -> None:
    rows = depot_throughput.throughput_rows(depot_throughput.throughput_report(world, START, END))
    assert [row["depot_code"] for row in rows] == ["NORTH", "SOUTH", "EAST", "WEST"]
    assert rows[0]["reasons"] == "throughput_above_fleet;backlog_present"
    assert rows[3]["rank"] is None
    with raises_code(ValidationError, "bad_report"):
        depot_throughput.throughput_rows({"depots": [{"depot_code": "NORTH"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_throughput.throughput_rows({})


def test_offset_text_equivalent(world: Store) -> None:
    by_text = depot_throughput.throughput_report(
        world, "2026-02-02T11:00:00+02:00", "2026-02-12T11:00:00+02:00"
    )
    assert by_text == depot_throughput.throughput_report(world, START, END)


def test_no_movements_is_unrated_but_ranked(store: Store) -> None:
    depot = insert_depot(store, "AAA")
    category = insert_category(store, "POWER")
    insert_asset(store, "GEN-1", depot, category)
    report = depot_throughput.throughput_report(store, START, END)
    row = report["depots"][0]
    assert row["rank"] == 1
    assert row["band"] == "unrated"
    assert row["throughput_index"] is None
    assert row["counter_movements"] == 0
    assert report["totals"]["movements_per_day"] == 0.0


def test_empty_store(store: Store) -> None:
    report = depot_throughput.throughput_report(store, START, END)
    assert report["depots"] == []
    assert report["depot_count"] == 0
    assert report["totals"]["counter_movements"] == 0
    assert report["totals"]["movements_per_asset"] is None
    assert report["totals"]["distinct_checkouts"] == 0
    assert report["totals"]["average_hire_days"] is None


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None


def test_validation_matrix(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        depot_throughput.throughput_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_throughput.throughput_report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        depot_throughput.throughput_report(world, START, START + timedelta(days=3661))
    naive = datetime(2026, 2, 2, 9, 0)
    with raises_code(ValidationError, "bad_time"):
        depot_throughput.throughput_report(world, naive, END)
    offset_less = datetime(2026, 2, 2, 9, 0, tzinfo=_OffsetLess())
    with raises_code(ValidationError, "bad_time"):
        depot_throughput.throughput_report(world, offset_less, END)
    fractional = START + timedelta(microseconds=1)
    with raises_code(ValidationError, "bad_time"):
        depot_throughput.throughput_report(world, fractional, END)
    with raises_code(ValidationError, "bad_time"):
        depot_throughput.throughput_report(world, "2026-02-02T09:00:00.500Z", END)
    for bad_limit in (0, -1, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            depot_throughput.throughput_report(world, START, END, limit=bad_limit)
    # Absurd digit counts are refused without rendering the value.
    with raises_code(ValidationError, "bad_int"):
        depot_throughput.throughput_report(world, START, END, limit=10**5000)
    aware = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)
    assert depot_throughput.throughput_report(world, aware, END)["depot_count"] == 4
