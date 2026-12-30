"""Depot scorecard: exact figures composed from the existing reports."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import START, insert_depot, insert_reservation, raises_code, seed_fleet, stamp
from kitward import customer_surveys, depot_performance, reports
from kitward.errors import ValidationError
from kitward.store import Store

END = START + timedelta(days=7)


def _rental(
    store: Store,
    reservation_id: int,
    *,
    due_days: float,
    returned_days: float | None,
) -> int:
    status = "returned" if returned_days is not None else "out"
    returned = stamp(START + timedelta(days=returned_days)) if returned_days else None
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (
            reservation_id,
            stamp(START),
            stamp(START + timedelta(days=due_days)),
            returned,
            status,
            stamp(START),
        ),
    )
    return int(cursor.lastrowid or 0)


def _charge(store: Store, rental_id: int, kind: str, cents: int, *, days: float) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, ?, ?, '', ?)",
        (rental_id, kind, cents, stamp(START + timedelta(days=days))),
    )


def _maintenance(
    store: Store, asset_id: int, *, days: float, cost: int, status: str = "done"
) -> None:
    starts = START + timedelta(days=days)
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)",
        (
            asset_id,
            stamp(starts),
            stamp(starts + timedelta(days=1)),
            status,
            cost,
            stamp(START),
        ),
    )


@pytest.fixture()
def world(store: Store) -> Store:
    seed_fleet(store)
    insert_depot(store, "EAST", active=0)
    with store.transaction():
        # GEN-1 (NORTH) two days, returned a day late.
        r1 = insert_reservation(
            store,
            1,
            [(1, 10000)],
            starts_at=stamp(START),
            ends_at=stamp(START + timedelta(days=2)),
            quoted_cents=20000,
        )
        rental1 = _rental(store, r1, due_days=2, returned_days=3)
        _charge(store, rental1, "rental", 20000, days=0)
        _charge(store, rental1, "late", 10000, days=3)
        _charge(store, rental1, "other", 777, days=7)  # at window end: excluded
        # DRILL-1 (SOUTH) one day, returned on time.
        r2 = insert_reservation(
            store,
            1,
            [(3, 4000)],
            starts_at=stamp(START),
            ends_at=stamp(START + timedelta(days=1)),
            quoted_cents=4000,
        )
        rental2 = _rental(store, r2, due_days=1, returned_days=1)
        _charge(store, rental2, "rental", 4000, days=0)
        # Cross-depot GEN-2 + DRILL-1, still out past its due instant.
        r3 = insert_reservation(
            store,
            2,
            [(2, 15000), (3, 4000)],
            starts_at=stamp(START + timedelta(days=1)),
            ends_at=stamp(START + timedelta(days=3)),
            quoted_cents=38000,
        )
        rental3 = _rental(store, r3, due_days=3, returned_days=None)
        _charge(store, rental3, "rental", 38000, days=1)
        # A draft holds nothing; a lineless rental's charge is unattributed.
        insert_reservation(
            store,
            2,
            [(4, 2500)],
            starts_at=stamp(START),
            ends_at=stamp(END),
            status="draft",
            quoted_cents=17500,
        )
        r5 = insert_reservation(
            store,
            1,
            [],
            starts_at=stamp(START),
            ends_at=stamp(START + timedelta(days=1)),
            quoted_cents=0,
        )
        rental5 = _rental(store, r5, due_days=1, returned_days=1)
        _charge(store, rental5, "other", 333, days=2)
        _maintenance(store, 1, days=1, cost=7500)
        _maintenance(store, 3, days=1, cost=9999, status="scheduled")
        _maintenance(store, 4, days=7, cost=1111)  # starts at window end
    customer_surveys.record_survey(
        store, "tester", rental1, 5, at=START + timedelta(days=3, hours=1)
    )
    customer_surveys.record_survey(
        store, "tester", rental2, 2, at=START + timedelta(days=1, hours=1)
    )
    return store


def test_scorecard_exact_figures(world: Store) -> None:
    result = depot_performance.depot_scorecard(world, START, END)
    assert result["starts_at"] == stamp(START)
    assert result["ends_at"] == stamp(END)
    assert result["window_seconds"] == 604800
    depots = {row["depot_code"]: row for row in result["depots"]}
    assert list(depots) == ["EAST", "NORTH", "SOUTH", "unattributed"]

    north = depots["NORTH"]
    assert north["asset_count"] == 2
    assert north["booked_seconds"] == 345600
    assert north["capacity_seconds"] == 1209600
    assert north["utilization_percent"] == 28.57
    assert north["revenue_cents"] == 49000
    assert north["maintenance_cost_cents"] == 7500
    assert north["profit_cents"] == 41500
    assert north["due_lines"] == 2
    assert north["overdue_lines"] == 2
    assert north["overdue_rate_percent"] == 100.0
    assert north["survey_count"] == 1
    assert north["survey_average_score"] == 5.0
    assert north["survey_low_score_count"] == 0

    south = depots["SOUTH"]
    assert south["booked_seconds"] == 259200
    assert south["utilization_percent"] == 21.43
    assert south["revenue_cents"] == 23000
    assert south["maintenance_cost_cents"] == 0
    assert south["profit_cents"] == 23000
    assert south["due_lines"] == 2
    assert south["overdue_lines"] == 1
    assert south["overdue_rate_percent"] == 50.0
    assert south["survey_average_score"] == 2.0
    assert south["survey_low_score_count"] == 1

    east = depots["EAST"]
    assert east["active"] is False
    assert east["asset_count"] == 0
    assert east["utilization_percent"] is None
    assert east["overdue_rate_percent"] is None
    assert east["survey_average_score"] is None
    assert east["revenue_cents"] == 0

    assert depots["unattributed"]["revenue_cents"] == 333
    assert depots["unattributed"]["profit_cents"] == 333

    totals = result["totals"]
    assert totals["asset_count"] == 4
    assert totals["booked_seconds"] == 604800
    assert totals["utilization_percent"] == 25.0
    assert totals["revenue_cents"] == 72333
    assert totals["maintenance_cost_cents"] == 7500
    assert totals["profit_cents"] == 64833
    assert totals["due_lines"] == 4
    assert totals["overdue_lines"] == 3
    assert totals["overdue_rate_percent"] == 75.0
    assert totals["survey_count"] == 2
    assert totals["survey_average_score"] == 3.5
    assert totals["survey_low_score_count"] == 1
    assert result["survey_unreadable_records"] == 0


def test_scorecard_reconciles_with_source_reports(world: Store) -> None:
    result = depot_performance.depot_scorecard(world, START, END)
    profit = reports.depot_profit(world, START, END)
    assert result["totals"]["revenue_cents"] == profit["totals"]["revenue_cents"]
    assert result["totals"]["maintenance_cost_cents"] == profit["totals"]["maintenance_cost_cents"]
    booked = sum(row["booked_seconds"] for row in reports.utilization(world, START, END))
    assert result["totals"]["booked_seconds"] == booked
    summary = customer_surveys.survey_summary(world, starts_at=START, ends_at=END)
    assert result["totals"]["survey_count"] == summary["count"]


def test_scorecard_is_read_only_and_rows_flatten(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    result = depot_performance.depot_scorecard(world, stamp(START), stamp(END))
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    rows = depot_performance.scorecard_rows(result)
    assert [row["depot_code"] for row in rows] == [
        "EAST",
        "NORTH",
        "SOUTH",
        "unattributed",
    ]
    assert rows[1]["profit_cents"] == 41500
    with raises_code(ValidationError, "bad_report"):
        depot_performance.scorecard_rows({"depots": "nope"})


def test_empty_store_zero_filled(store: Store) -> None:
    seed_fleet(store)
    result = depot_performance.depot_scorecard(store, START, END)
    assert [row["depot_code"] for row in result["depots"]] == ["NORTH", "SOUTH"]
    assert result["totals"]["revenue_cents"] == 0
    assert result["totals"]["utilization_percent"] == 0.0
    assert result["totals"]["overdue_rate_percent"] is None
    assert result["totals"]["survey_average_score"] is None


def test_bad_windows_refused(store: Store) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, "bad_window"):
        depot_performance.depot_scorecard(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_performance.depot_scorecard(store, START, START)
    with raises_code(ValidationError, "bad_time"):
        depot_performance.depot_scorecard(store, START.replace(microsecond=500000), END)
    with raises_code(ValidationError, "bad_time"):
        depot_performance.depot_scorecard(store, START.replace(tzinfo=None), END)
