"""Depot damage trend over calendar months, exact."""

from __future__ import annotations

from conftest import (
    assert_trend_validation,
    audit_count,
    by_code,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    insert_still_out_hire,
    month_field,
    raises_code,
    seed_monthly_damage_hires,
)
from kitward.depot_damage_trend import (
    depot_damage_trend,
    depot_damage_trend_report,
    depot_damage_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
NORTH_DAMAGED = (0, 0, 1, 1, 2, 2)
SOUTH_DAMAGED = (2, 2, 1, 1, 0, 0)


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
    march_north = seed_monthly_damage_hires(
        store,
        customer,
        gen,
        saw,
        first_damaged=NORTH_DAMAGED,
        second_damaged=SOUTH_DAMAGED,
        first_gross_cents=60000,
        second_gross_cents=20000,
    )
    # A credit booked in August against the March incident still
    # lands in March: the cohort reads the ledger as it stands now.
    insert_charge(store, march_north, "damage", -6000, "2026-08-01T00:00:00Z")
    # One generator hire still out at the window end, damage charged.
    insert_still_out_hire(store, customer, [gen])
    insert_charge(store, 900, "damage", 70000, "2026-06-19T00:00:00Z")
    store.connection.commit()


def test_worsening_and_improving_depots_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = depot_damage_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["severe_net_cents"] == 50000
    entries = by_code(report["depots"], "depot_code")
    north, south = entries["NORTH"], entries["SOUTH"]
    east, west = entries["EAST"], entries["WEST"]

    assert month_field(north["months"], "damage_rate_percent") == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert month_field(north["months"], "net_cents") == [0, 0, 54000, 60000, 120000, 120000]
    assert north["returns"] == 12 and north["damaged"] == 6 and north["clean"] == 6
    assert north["damage_rate_percent"] == 50.0
    assert north["slope_points_per_month"] == 22.86
    assert north["intercept_percent"] == -7.14
    assert north["direction"] == "strong_worsening"
    assert north["first_half_rate_percent"] == 16.67
    assert north["second_half_rate_percent"] == 83.33
    assert north["half_rate_change_points"] == 66.67
    assert north["recent_momentum_points"] == 66.67
    assert north["peak_month"] == "2026-05" and north["peak_rate_percent"] == 100.0
    assert north["trough_month"] == "2026-01" and north["trough_rate_percent"] == 0.0
    assert north["longest_damage_streak"] == 4 and north["longest_clean_streak"] == 2
    assert north["charges"] == 7 and north["gross_cents"] == 360000
    assert north["credits_cents"] == -6000 and north["net_cents"] == 354000
    assert north["average_net_per_damaged_cents"] == 59000
    assert north["average_net_per_return_cents"] == 29500
    assert north["max_net_cents"] == 60000 and north["severe"] == 6
    assert north["share_of_damaged_percent"] == 50.0
    assert north["share_of_net_percent"] == 74.68 and north["rank"] == 1
    assert north["fleet_assets"] == 2 and north["rentable_assets"] == 2
    assert north["assets"] == 1 and north["lines"] == 12 and north["customers"] == 1
    assert north["open_damaged"] == 1 and north["open_net_cents"] == 70000
    assert north["reasons"] == [
        "rate_worsening",
        "high_damage_rate",
        "severe_damage",
        "credits_present",
        "open_damage",
    ]

    assert south["slope_points_per_month"] == -22.86
    assert south["direction"] == "strong_improvement"
    assert south["half_rate_change_points"] == -66.67
    assert south["charges"] == 6 and south["gross_cents"] == 120000
    assert south["credits_cents"] == 0 and south["net_cents"] == 120000
    assert south["average_net_per_damaged_cents"] == 20000
    assert south["share_of_net_percent"] == 25.32 and south["severe"] == 0
    assert south["open_damaged"] == 0 and south["rank"] == 2
    assert south["reasons"] == ["rate_improving", "high_damage_rate"]

    assert east["active"] is False and east["direction"] == "no_returns"
    assert east["reasons"] == ["inactive_depot", "no_returns", "no_rentable_assets"]
    assert east["damage_rate_percent"] is None
    assert east["average_net_per_damaged_cents"] is None
    assert east["months"][0]["damage_rate_percent"] is None
    assert west["fleet_assets"] == 1 and west["rentable_assets"] == 0
    assert west["reasons"] == ["no_returns", "no_rentable_assets"]

    totals = report["totals"]
    assert totals["returns"] == 24 and totals["damaged"] == 12 and totals["clean"] == 12
    assert totals["damage_rate_percent"] == 50.0
    assert totals["charges"] == 13 and totals["gross_cents"] == 480000
    assert totals["credits_cents"] == -6000 and totals["net_cents"] == 474000
    assert totals["severe"] == 6
    assert totals["open_damaged"] == 1 and totals["open_net_cents"] == 70000
    assert totals["depots"] == 4 and totals["active_depots"] == 3
    assert totals["depots_with_damage"] == 2 and totals["unattributed_returns"] == 0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_depot"] == "NORTH"
    assert totals["highest_rate_depot"] == "NORTH"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_returns"] == 2
    assert month_field(report["months"], "damage_rate_percent") == [50.0] * 6
    assert month_field(report["months"], "net_cents") == [
        40000,
        40000,
        74000,
        80000,
        120000,
        120000,
    ]
    assert all(month_field(report["months"], "complete"))


def test_category_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    power = depot_damage_trend_report(store, START, END, category_code="POWER")
    entries = by_code(power["depots"], "depot_code")
    assert entries["NORTH"]["returns"] == 12 and entries["NORTH"]["damaged"] == 6
    assert entries["SOUTH"]["direction"] == "no_returns"
    assert power["totals"]["returns"] == 12 and power["totals"]["damaged"] == 6
    assert power["totals"]["net_cents"] == 354000
    assert power["totals"]["open_damaged"] == 1
    limited = depot_damage_trend_report(store, START, END, limit=1)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["damaged"] == 12

    single = depot_damage_trend(store, "SOUTH", START, END)
    assert single["rank"] == 2 and single["fleet_damaged"] == 12
    with raises_code(NotFoundError, "depot_not_found"):
        depot_damage_trend(store, "NOPE", START, END)

    rows = depot_damage_trend_rows(depot_damage_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(int(row["damaged"]) for row in rows) == 12
    assert sum(int(row["net_cents"]) for row in rows) == 474000
    assert rows[0]["depot_code"] == "NORTH" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        depot_damage_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_damage_trend_rows({})


def test_cross_depot_lineless_and_fully_credited(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    # Cross-depot hire back in February, damaged: counted once, in
    # full, at the first line's depot (NORTH before SOUTH).
    insert_returned_rental(
        store,
        1,
        customer,
        [saw, gen],
        checked_out_at="2026-02-08T00:00:00Z",
        due_at="2026-02-10T00:00:00Z",
        deposit_held_cents=100000,
    )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    insert_charge(store, 1, "damage", -1001, "2026-02-12T00:00:00Z")
    # Line-less rental back in March, damaged: unattributed.
    store.connection.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (2, ?, '2026-03-08T00:00:00Z', '2026-03-10T00:00:00Z', "
        "'fulfilled', '2026-03-01T00:00:00Z')",
        (customer,),
    )
    store.connection.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (2, 2, "
        "'2026-03-08T00:00:00Z', '2026-03-10T00:00:00Z', '2026-03-10T00:00:00Z', "
        "'returned', 0, '2026-03-08T00:00:00Z')"
    )
    insert_charge(store, 2, "damage", 777, "2026-03-10T00:00:00Z")
    # Saw back in April, damage fully credited: still a damaged return.
    insert_returned_rental(
        store,
        3,
        customer,
        [saw],
        checked_out_at="2026-04-08T00:00:00Z",
        due_at="2026-04-10T00:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 3, "damage", 5000, "2026-04-10T00:00:00Z")
    insert_charge(store, 3, "damage", -5000, "2026-04-11T00:00:00Z")
    store.connection.commit()

    report = depot_damage_trend_report(store, START, "2026-05-01T00:00:00Z")
    entries = by_code(report["depots"], "depot_code")
    north_entry, south_entry = entries["NORTH"], entries["SOUTH"]
    unattributed = entries["unattributed"]
    assert north_entry["returns"] == 1 and north_entry["damaged"] == 1
    assert north_entry["charges"] == 2 and north_entry["gross_cents"] == 10001
    assert north_entry["credits_cents"] == -1001 and north_entry["net_cents"] == 9000
    assert north_entry["lines"] == 2 and north_entry["assets"] == 2
    assert north_entry["direction"] == "insufficient_data"
    assert south_entry["returns"] == 1 and south_entry["damaged"] == 1
    assert south_entry["net_cents"] == 0
    assert "fully_credited" in south_entry["reasons"]
    assert unattributed["returns"] == 1 and unattributed["damaged"] == 1
    assert unattributed["net_cents"] == 777 and unattributed["lines"] == 0
    assert "no_rentable_assets" not in unattributed["reasons"]
    assert report["totals"]["returns"] == 3 and report["totals"]["damaged"] == 3
    assert report["totals"]["gross_cents"] == 15778
    assert report["totals"]["credits_cents"] == -6001
    assert report["totals"]["net_cents"] == 9777
    assert report["totals"]["unattributed_returns"] == 1
    assert report["totals"]["depots"] == 2
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = depot_damage_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and early-March returns: NORTH damaged 0+1, SOUTH 2+1, of eight.
    assert report["totals"]["returns"] == 8 and report["totals"]["damaged"] == 4
    offset = depot_damage_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = depot_damage_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = depot_damage_trend_report(store, START, END)
    assert report["depots"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["damage_rate_percent"] is None
    assert report["totals"]["fastest_worsening_depot"] is None
    assert report["totals"]["highest_rate_depot"] is None


def test_validation(store: Store) -> None:
    seed_world(store)
    assert_trend_validation(depot_damage_trend_report, store, START, END)
    with raises_code(NotFoundError, "category_not_found"):
        depot_damage_trend_report(store, START, END, category_code="NOPE")
