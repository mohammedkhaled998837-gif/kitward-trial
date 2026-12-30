"""Depot benchmark ranking: exact scores against the fleet benchmark."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import (
    START,
    audit_count,
    insert_depot,
    insert_reservation,
    raises_code,
    seed_fleet,
    stamp,
)
from kitward import customer_surveys, depot_benchmark, depot_performance
from kitward.errors import NotFoundError, ValidationError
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
        # A lineless rental's charge is unattributed, never ranked.
        r4 = insert_reservation(
            store,
            1,
            [],
            starts_at=stamp(START),
            ends_at=stamp(START + timedelta(days=1)),
            quoted_cents=0,
        )
        rental4 = _rental(store, r4, due_days=1, returned_days=1)
        _charge(store, rental4, "other", 333, days=2)
        starts = START + timedelta(days=1)
        store.connection.execute(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, "
            "status, cost_cents, created_at) VALUES (1, 'service', ?, ?, 'done', "
            "7500, ?)",
            (stamp(starts), stamp(starts + timedelta(days=1)), stamp(START)),
        )
    customer_surveys.record_survey(
        store, "tester", rental1, 5, at=START + timedelta(days=3, hours=1)
    )
    customer_surveys.record_survey(
        store, "tester", rental2, 2, at=START + timedelta(days=1, hours=1)
    )
    return store


def test_benchmark_ranking_exact(world: Store) -> None:
    result = depot_benchmark.depot_benchmark(world, START, END)
    assert result["starts_at"] == stamp(START)
    assert result["ends_at"] == stamp(END)
    assert result["window_seconds"] == 604800
    assert [row["depot_code"] for row in result["depots"]] == ["NORTH", "SOUTH", "EAST"]

    benchmark = result["benchmark"]
    assert benchmark["asset_count"] == 4
    assert benchmark["booked_seconds"] == 604800
    assert benchmark["capacity_seconds"] == 2419200
    assert benchmark["utilization_percent"] == 25.0
    assert benchmark["median_utilization_percent"] == 25.0
    assert benchmark["revenue_cents"] == 72000
    assert benchmark["maintenance_cost_cents"] == 7500
    assert benchmark["profit_cents"] == 64500
    assert benchmark["profit_per_asset_cents"] == 16125.0
    assert benchmark["median_profit_per_asset_cents"] == 16125.0
    assert benchmark["revenue_per_booked_day_cents"] == 10285.71
    assert benchmark["profit_per_booked_day_cents"] == 9214.29
    assert benchmark["due_lines"] == 4
    assert benchmark["overdue_lines"] == 3
    assert benchmark["overdue_rate_percent"] == 75.0
    assert benchmark["survey_count"] == 2
    assert benchmark["survey_average_score"] == 3.5

    north, south, east = result["depots"]
    assert north["rank"] == 1
    assert north["percentile"] == 100.0
    assert north["score"] == 65.16
    assert north["band"] == "strong"
    assert north["available_points"] == 100
    assert north["components"]["utilization"]["points"] == 26.67
    assert north["components"]["profitability"]["points"] == 30.03
    assert north["components"]["reliability"]["points"] == 0.0
    assert north["components"]["maintenance_efficiency"]["points"] == 8.47
    assert north["utilization_percent"] == 28.57
    assert north["utilization_index"] == 114.29
    assert north["utilization_delta_points"] == 3.57
    assert north["revenue_share_percent"] == 68.06
    assert north["profit_share_percent"] == 64.34
    assert north["profit_per_asset_cents"] == 20750.0
    assert north["profit_per_asset_index"] == 128.68
    assert north["profit_per_asset_delta_cents"] == 4625.0
    assert north["revenue_per_booked_day_cents"] == 12250.0
    assert north["profit_per_booked_day_cents"] == 10375.0
    assert north["maintenance_share_percent"] == 15.31
    assert north["overdue_rate_percent"] == 100.0
    assert north["overdue_delta_points"] == 25.0
    assert north["survey_average_score"] == 5.0
    assert north["reasons"] == [
        "above_benchmark_utilization",
        "above_benchmark_profit_per_asset",
        "overdue_above_benchmark",
    ]

    assert south["rank"] == 2
    assert south["percentile"] == 0.0
    assert south["score"] == 56.64
    assert south["band"] == "average"
    assert south["components"]["utilization"]["points"] == 20.0
    assert south["components"]["profitability"]["points"] == 16.64
    assert south["components"]["reliability"]["points"] == 10.0
    assert south["components"]["maintenance_efficiency"]["points"] == 10.0
    assert south["utilization_index"] == 85.71
    assert south["utilization_delta_points"] == -3.57
    assert south["profit_per_asset_index"] == 71.32
    assert south["profit_per_asset_delta_cents"] == -4625.0
    assert south["revenue_per_booked_day_cents"] == 7666.67
    assert south["maintenance_share_percent"] == 0.0
    assert south["overdue_delta_points"] == -25.0
    assert south["reasons"] == [
        "below_benchmark_utilization",
        "below_benchmark_profit_per_asset",
        "overdue_below_benchmark",
    ]

    assert east["rank"] is None
    assert east["percentile"] is None
    assert east["score"] is None
    assert east["band"] == "unrated"
    assert east["available_points"] == 0
    assert east["utilization_percent"] is None
    assert east["profit_per_asset_cents"] is None
    assert east["reasons"] == ["inactive", "no_assets"]
    assert all(not c["available"] for c in east["components"].values())

    totals = result["totals"]
    assert totals["depot_count"] == 3
    assert totals["rated_count"] == 2
    assert totals["unrated_count"] == 1
    assert totals["returned_count"] == 3
    assert totals["truncated"] is False
    assert totals["unattributed_revenue_cents"] == 333
    assert totals["unattributed_profit_cents"] == 333
    assert totals["revenue_including_unattributed_cents"] == 72333
    assert totals["profit_including_unattributed_cents"] == 64833
    assert totals["leader_code"] == "NORTH"
    assert totals["laggard_code"] == "SOUTH"


def test_benchmark_reconciles_with_scorecard(world: Store) -> None:
    result = depot_benchmark.depot_benchmark(world, START, END)
    scorecard = depot_performance.depot_scorecard(world, START, END)
    assert (
        result["totals"]["revenue_including_unattributed_cents"]
        == scorecard["totals"]["revenue_cents"]
    )
    assert (
        result["totals"]["profit_including_unattributed_cents"]
        == scorecard["totals"]["profit_cents"]
    )
    assert result["benchmark"]["booked_seconds"] == scorecard["totals"]["booked_seconds"]
    by_code = {row["depot_code"]: row for row in scorecard["depots"]}
    for entry in result["depots"]:
        source = by_code[entry["depot_code"]]
        assert entry["revenue_cents"] == source["revenue_cents"]
        assert entry["profit_cents"] == source["profit_cents"]
        assert entry["booked_seconds"] == source["booked_seconds"]


def test_limit_caps_after_ranking_totals_intact(world: Store) -> None:
    result = depot_benchmark.depot_benchmark(world, START, END, limit=1)
    assert [row["depot_code"] for row in result["depots"]] == ["NORTH"]
    assert result["totals"]["returned_count"] == 1
    assert result["totals"]["truncated"] is True
    assert result["totals"]["depot_count"] == 3
    assert result["benchmark"]["profit_cents"] == 64500


def test_single_depot_keeps_rank_and_unknown_refused(world: Store) -> None:
    entry = depot_benchmark.depot_benchmark_entry(world, "SOUTH", START, END)
    assert entry["depot"]["depot_code"] == "SOUTH"
    assert entry["depot"]["rank"] == 2
    assert entry["depot"]["score"] == 56.64
    assert entry["benchmark"]["utilization_percent"] == 25.0
    with raises_code(NotFoundError, "depot_not_found"):
        depot_benchmark.depot_benchmark_entry(world, "WEST", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_benchmark.depot_benchmark_entry(world, "unattributed", START, END)
    with raises_code(ValidationError, "bad_code"):
        depot_benchmark.depot_benchmark_entry(world, "bad code!", START, END)


def test_quiet_fleet_scores_measured_zeroes(store: Store) -> None:
    seed_fleet(store)
    result = depot_benchmark.depot_benchmark(store, START, END)
    assert [row["depot_code"] for row in result["depots"]] == ["NORTH", "SOUTH"]
    assert result["benchmark"]["utilization_percent"] == 0.0
    assert result["benchmark"]["profit_per_asset_cents"] == 0.0
    assert result["benchmark"]["overdue_rate_percent"] is None
    for entry in result["depots"]:
        # Utilization measured at zero; profitability sign band at zero
        # earns half of 35; reliability and maintenance unmeasured.
        assert entry["available_points"] == 70
        assert entry["components"]["utilization"]["points"] == 0.0
        assert entry["components"]["profitability"]["points"] == 17.5
        assert entry["components"]["reliability"]["available"] is False
        assert entry["score"] == 25.0
        assert entry["band"] == "lagging"
        assert entry["utilization_index"] is None
        assert entry["utilization_delta_points"] == 0.0
        assert entry["profit_per_asset_index"] is None
        assert entry["reasons"] == ["no_bookings"]
    assert result["depots"][0]["rank"] == 1
    assert result["depots"][1]["rank"] == 2


def test_negative_fleet_profit_uses_sign_band(store: Store) -> None:
    seed_fleet(store)
    with store.transaction():
        reservation = insert_reservation(
            store,
            1,
            [(1, 10000)],
            starts_at=stamp(START),
            ends_at=stamp(START + timedelta(days=1)),
            quoted_cents=10000,
        )
        rental = _rental(store, reservation, due_days=1, returned_days=1)
        _charge(store, rental, "other", -1000, days=0)
    result = depot_benchmark.depot_benchmark(store, START, END)
    by_code = {row["depot_code"]: row for row in result["depots"]}
    # Fleet profit per asset is -250, so no ratio index is presented.
    assert result["benchmark"]["profit_per_asset_cents"] == -250.0
    assert by_code["NORTH"]["profit_per_asset_cents"] == -500.0
    assert by_code["NORTH"]["profit_per_asset_index"] is None
    assert by_code["NORTH"]["components"]["profitability"]["points"] == 0.0
    assert by_code["NORTH"]["reasons"] == [
        "loss_making",
        "above_benchmark_utilization",
    ]
    assert by_code["SOUTH"]["components"]["profitability"]["points"] == 17.5
    # NORTH still leads on utilization and reliability despite the loss:
    # (35 + 0 + 20) / 90 renormalised, against SOUTH's 17.5 / 70.
    assert by_code["NORTH"]["score"] == 61.11
    assert by_code["SOUTH"]["score"] == 25.0
    assert by_code["NORTH"]["rank"] == 1
    assert by_code["SOUTH"]["rank"] == 2


def test_read_only_offset_equivalence_and_rows(world: Store) -> None:
    before = audit_count(world)
    result = depot_benchmark.depot_benchmark(world, "2026-02-02T11:00:00+02:00", stamp(END))
    assert audit_count(world) == before
    assert result["starts_at"] == stamp(START)
    rows = depot_benchmark.benchmark_rows(result)
    assert [row["depot_code"] for row in rows] == ["NORTH", "SOUTH", "EAST"]
    assert rows[0]["rank"] == 1
    assert rows[0]["utilization_points"] == 26.67
    assert rows[0]["reliability_points"] == 0.0
    assert "above_benchmark_utilization" in rows[0]["reasons"]
    assert "components" not in rows[0]
    with raises_code(ValidationError, "bad_report"):
        depot_benchmark.benchmark_rows({"depots": "nope"})
    with raises_code(ValidationError, "bad_report"):
        depot_benchmark.benchmark_rows({"depots": [{"depot_code": "NORTH"}]})


def test_validation_matrix(store: Store) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, "bad_window"):
        depot_benchmark.depot_benchmark(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_benchmark.depot_benchmark(store, START, START)
    with raises_code(ValidationError, "bad_time"):
        depot_benchmark.depot_benchmark(store, START.replace(microsecond=1), END)
    with raises_code(ValidationError, "bad_time"):
        depot_benchmark.depot_benchmark(store, START.replace(tzinfo=None), END)
    for bad_limit in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            depot_benchmark.depot_benchmark(store, START, END, limit=bad_limit)  # type: ignore[arg-type]
