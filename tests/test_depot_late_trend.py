"""Depot late trend over calendar months, exact."""

from __future__ import annotations

from conftest import (
    assert_trend_validation,
    audit_count,
    by_code,
    hire_returned_at,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_still_out_hire,
    raises_code,
    seed_monthly_late_hires,
)
from kitward.depot_late_trend import (
    depot_late_trend,
    depot_late_trend_report,
    depot_late_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
NORTH_LATE = (0, 0, 1, 1, 2, 2)
SOUTH_LATE = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    insert_asset(store, "OLD-1", west, power, status="retired")
    seed_monthly_late_hires(
        store,
        customer,
        [gen],
        [saw],
        first_late=NORTH_LATE,
        second_late=SOUTH_LATE,
        first_charged_cents=15000,
        second_charged_cents=20000,
    )
    insert_still_out_hire(store, customer, [gen])


def test_worsening_and_improving_depots_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = depot_late_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["grace_seconds"] == 7200
    entries = by_code(report["depots"], "depot_code")
    north, south = entries["NORTH"], entries["SOUTH"]
    east, west = entries["EAST"], entries["WEST"]

    assert [m["late_rate_percent"] for m in north["months"]] == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert north["returns"] == 12 and north["late"] == 6 and north["on_time"] == 6
    assert north["within_grace"] == 0 and north["early"] == 0
    assert north["late_rate_percent"] == 50.0
    assert north["slope_points_per_month"] == 22.86
    assert north["intercept_percent"] == -7.14
    assert north["direction"] == "strong_worsening"
    assert north["first_half_rate_percent"] == 16.67
    assert north["second_half_rate_percent"] == 83.33
    assert north["half_rate_change_points"] == 66.67
    assert north["recent_momentum_points"] == 66.67
    assert north["peak_month"] == "2026-05" and north["peak_rate_percent"] == 100.0
    assert north["trough_month"] == "2026-01" and north["trough_rate_percent"] == 0.0
    assert north["longest_late_streak"] == 4 and north["longest_clean_streak"] == 2
    assert north["late_days"] == 12 and north["average_late_days"] == 2.0
    assert north["max_late_days"] == 2 and north["late_seconds"] == 6 * 50 * 3600
    assert north["expected_cents"] == 120000 and north["charged_cents"] == 90000
    assert north["variance_cents"] == -30000
    assert north["share_of_late_percent"] == 50.0 and north["rank"] == 1
    assert north["fleet_assets"] == 2 and north["rentable_assets"] == 2
    assert north["assets"] == 1 and north["lines"] == 12 and north["customers"] == 1
    assert north["still_out_overdue"] == 1 and north["still_out_billable"] == 1
    assert north["still_out_max_days"] == 11
    assert north["reasons"] == [
        "rate_worsening",
        "high_late_rate",
        "fees_waived",
        "still_out_overdue",
    ]

    assert south["slope_points_per_month"] == -22.86
    assert south["direction"] == "strong_improvement"
    assert south["half_rate_change_points"] == -66.67
    assert south["expected_cents"] == 120000 and south["charged_cents"] == 120000
    assert south["variance_cents"] == 0 and south["still_out_overdue"] == 0
    assert south["rank"] == 2
    assert south["reasons"] == ["rate_improving", "high_late_rate"]

    assert east["active"] is False and east["direction"] == "no_returns"
    assert east["reasons"] == ["inactive_depot", "no_returns", "no_rentable_assets"]
    assert east["late_rate_percent"] is None and east["average_late_days"] is None
    assert east["months"][0]["late_rate_percent"] is None
    assert west["fleet_assets"] == 1 and west["rentable_assets"] == 0
    assert west["reasons"] == ["no_returns", "no_rentable_assets"]

    totals = report["totals"]
    assert totals["returns"] == 24 and totals["late"] == 12
    assert totals["late_rate_percent"] == 50.0
    assert totals["late_days"] == 24 and totals["expected_cents"] == 240000
    assert totals["charged_cents"] == 210000 and totals["variance_cents"] == -30000
    assert totals["still_out_overdue"] == 1 and totals["still_out_billable"] == 1
    assert totals["depots"] == 4 and totals["active_depots"] == 3
    assert totals["depots_with_late"] == 2 and totals["unattributed_returns"] == 0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_depot"] == "NORTH"
    assert totals["highest_rate_depot"] == "NORTH"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_returns"] == 2
    assert [m["late_rate_percent"] for m in report["months"]] == [50.0] * 6
    assert all(m["complete"] for m in report["months"])


def test_category_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    power = depot_late_trend_report(store, START, END, category_code="POWER")
    entries = by_code(power["depots"], "depot_code")
    assert entries["NORTH"]["returns"] == 12 and entries["NORTH"]["late"] == 6
    assert entries["SOUTH"]["direction"] == "no_returns"
    assert power["totals"]["returns"] == 12 and power["totals"]["late"] == 6
    assert power["totals"]["still_out_overdue"] == 1
    limited = depot_late_trend_report(store, START, END, limit=1)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["late"] == 12

    single = depot_late_trend(store, "SOUTH", START, END)
    assert single["rank"] == 2 and single["fleet_late"] == 12
    with raises_code(NotFoundError, "depot_not_found"):
        depot_late_trend(store, "NOPE", START, END)

    rows = depot_late_trend_rows(depot_late_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(int(row["late"]) for row in rows) == 12
    assert sum(int(row["charged_cents"]) for row in rows) == 210000
    assert rows[0]["depot_code"] == "NORTH" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        depot_late_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_late_trend_rows({})


def test_cross_depot_lineless_grace_and_early(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    # Cross-depot hire due 10 Feb, back 11 Feb 03:00: 27 hours over,
    # two billable days, counted once at the first line's depot.
    hire_returned_at(
        store,
        1,
        customer,
        [saw, gen],
        checked_out_at="2026-02-08T00:00:00Z",
        due_at="2026-02-10T00:00:00Z",
        returned_at="2026-02-11T03:00:00Z",
    )
    insert_charge(store, 1, "late", 10001, "2026-02-11T03:00:00Z")
    # Line-less rental due 10 Mar, back 12 Mar: unattributed, no rates.
    store.connection.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (2, ?, '2026-03-08T00:00:00Z', '2026-03-10T00:00:00Z', "
        "'fulfilled', '2026-03-01T00:00:00Z')",
        (customer,),
    )
    store.connection.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (2, 2, "
        "'2026-03-08T00:00:00Z', '2026-03-10T00:00:00Z', '2026-03-12T00:00:00Z', "
        "'returned', 0, '2026-03-08T00:00:00Z')"
    )
    insert_charge(store, 2, "late", 777, "2026-03-12T00:00:00Z")
    # Generator back an hour after due in April: within grace, not late.
    hire_returned_at(
        store,
        3,
        customer,
        [gen],
        checked_out_at="2026-04-08T00:00:00Z",
        due_at="2026-04-10T00:00:00Z",
        returned_at="2026-04-10T01:00:00Z",
    )
    # Saw back a day early in April.
    hire_returned_at(
        store,
        4,
        customer,
        [saw],
        checked_out_at="2026-04-08T00:00:00Z",
        due_at="2026-04-10T00:00:00Z",
        returned_at="2026-04-09T00:00:00Z",
    )
    store.connection.commit()

    report = depot_late_trend_report(store, START, "2026-05-01T00:00:00Z")
    entries = by_code(report["depots"], "depot_code")
    north_entry, south_entry = entries["NORTH"], entries["SOUTH"]
    unattributed = entries["unattributed"]
    assert north_entry["returns"] == 2 and north_entry["late"] == 1
    assert north_entry["within_grace"] == 1
    assert north_entry["late_days"] == 2
    assert north_entry["late_seconds"] == 27 * 3600 + 3600
    assert north_entry["expected_cents"] == 40000
    assert north_entry["charged_cents"] == 10001
    assert north_entry["variance_cents"] == -29999
    assert north_entry["lines"] == 3 and north_entry["assets"] == 2
    assert north_entry["direction"] == "insufficient_data"
    assert south_entry["returns"] == 1 and south_entry["late"] == 0
    assert south_entry["early"] == 1 and south_entry["on_time"] == 1
    assert unattributed["returns"] == 1 and unattributed["late"] == 1
    assert unattributed["late_days"] == 2 and unattributed["expected_cents"] == 0
    assert unattributed["charged_cents"] == 777 and unattributed["lines"] == 0
    assert report["totals"]["returns"] == 4 and report["totals"]["late"] == 2
    assert report["totals"]["charged_cents"] == 10778
    assert report["totals"]["expected_cents"] == 40000
    assert report["totals"]["unattributed_returns"] == 1
    assert report["totals"]["depots"] == 2
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["late_rate_percent"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = depot_late_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [m["label"] for m in report["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in report["months"]] == [False, True, False]
    # February and early-March returns: NORTH late 0+1, SOUTH late 2+1, of eight.
    assert report["totals"]["returns"] == 8 and report["totals"]["late"] == 4
    offset = depot_late_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = depot_late_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = depot_late_trend_report(store, START, END)
    assert report["depots"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["late_rate_percent"] is None
    assert report["totals"]["fastest_worsening_depot"] is None
    assert report["totals"]["highest_rate_depot"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(depot_late_trend_report, store, START, END)


def test_validation_category_filter(store: Store) -> None:
    seed_world(store)
    with raises_code(NotFoundError, "category_not_found"):
        depot_late_trend_report(store, START, END, category_code="NOPE")
