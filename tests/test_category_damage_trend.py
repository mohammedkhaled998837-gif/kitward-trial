"""Category damage trend over calendar months, exact."""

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
from kitward.category_damage_trend import (
    category_damage_trend,
    category_damage_trend_report,
    category_damage_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
POWER_DAMAGED = (0, 0, 1, 1, 2, 2)
TOOL_DAMAGED = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    march_gen = seed_monthly_damage_hires(
        store,
        customer,
        gen,
        saw,
        first_damaged=POWER_DAMAGED,
        second_damaged=TOOL_DAMAGED,
        first_gross_cents=60000,
        second_gross_cents=20000,
    )
    # Booked after the window: the ledger as it stands now counts it.
    insert_charge(store, march_gen, "damage", -6000, "2026-08-15T00:00:00Z")
    # One generator hire still out at the window end, damage charged.
    insert_still_out_hire(store, customer, [gen])
    insert_charge(store, 900, "damage", 70000, "2026-06-19T00:00:00Z")
    store.connection.commit()


def test_worsening_and_improving_categories_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = category_damage_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["severe_net_cents"] == 50000
    entries = by_code(report["categories"], "category_code")
    power, tool, empty = entries["POWER"], entries["TOOL"], entries["EMPTY"]

    assert power["assets"] == 2 and power["rentable_assets"] == 2
    assert month_field(power["months"], "damage_rate_percent") == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert power["returns"] == 12 and power["lines"] == 12 and power["damaged"] == 6
    assert power["clean"] == 6 and power["damage_rate_percent"] == 50.0
    assert power["slope_points_per_month"] == 22.86
    assert power["intercept_percent"] == -7.14
    assert power["direction"] == "strong_worsening"
    assert power["first_half_rate_percent"] == 16.67
    assert power["second_half_rate_percent"] == 83.33
    assert power["half_rate_change_points"] == 66.67
    assert power["recent_momentum_points"] == 66.67
    assert power["peak_month"] == "2026-05" and power["peak_rate_percent"] == 100.0
    assert power["trough_month"] == "2026-01" and power["trough_rate_percent"] == 0.0
    assert power["longest_damage_streak"] == 4 and power["longest_clean_streak"] == 2
    assert power["charges"] == 7
    assert power["gross_cents"] == 360000 and power["credits_cents"] == -6000
    assert power["net_cents"] == 354000
    assert power["average_net_per_damaged_cents"] == 59000
    assert power["average_net_per_return_cents"] == 29500
    assert power["max_net_cents"] == 60000 and power["severe"] == 6
    assert power["share_of_damaged_percent"] == 50.0
    assert power["share_of_net_percent"] == 74.68
    assert power["rank"] == 1
    assert power["open_damaged"] == 1 and power["open_net_cents"] == 70000
    assert power["reasons"] == [
        "rate_worsening",
        "high_damage_rate",
        "severe_damage",
        "credits_present",
        "open_damage",
    ]

    assert tool["assets"] == 1 and tool["slope_points_per_month"] == -22.86
    assert tool["direction"] == "strong_improvement"
    assert tool["half_rate_change_points"] == -66.67
    assert tool["charges"] == 6
    assert tool["gross_cents"] == 120000 and tool["credits_cents"] == 0
    assert tool["net_cents"] == 120000 and tool["severe"] == 0
    assert tool["share_of_net_percent"] == 25.32
    assert tool["open_damaged"] == 0
    assert tool["reasons"] == ["rate_improving", "high_damage_rate"]

    assert empty["assets"] == 0 and empty["rentable_assets"] == 0
    assert empty["direction"] == "no_returns"
    assert empty["reasons"] == ["no_returns", "empty"]
    assert empty["damage_rate_percent"] is None
    assert empty["average_net_per_damaged_cents"] is None
    assert empty["months"][0]["damage_rate_percent"] is None
    assert empty["rank"] == 3

    totals = report["totals"]
    assert totals["returns"] == 24 and totals["attributed_returns"] == 24
    assert totals["unattributed_returns"] == 0 and totals["lines"] == 24
    assert totals["damaged"] == 12 and totals["attributed_damaged"] == 12
    assert totals["clean"] == 12 and totals["damage_rate_percent"] == 50.0
    assert totals["charges"] == 13 and totals["attributed_charges"] == 13
    assert totals["gross_cents"] == 480000 and totals["gross_share_cents"] == 480000
    assert totals["credits_cents"] == -6000 and totals["credits_share_cents"] == -6000
    assert totals["net_cents"] == 474000 and totals["net_share_cents"] == 474000
    assert totals["severe"] == 6 and totals["attributed_severe"] == 6
    assert totals["open_damaged"] == 1 and totals["attributed_open_damaged"] == 1
    assert totals["open_net_cents"] == 70000 and totals["open_net_share_cents"] == 70000
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_category"] == "POWER"
    assert totals["highest_rate_category"] == "POWER"
    assert totals["categories"] == 3 and totals["categories_with_damage"] == 2
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_returns"] == 1
    assert month_field(report["months"], "damage_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_depot_filter_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = category_damage_trend_report(store, START, END, depot_code="NORTH")
    entries = by_code(north["categories"], "category_code")
    assert entries["POWER"]["returns"] == 12 and entries["POWER"]["damaged"] == 6
    assert entries["TOOL"]["direction"] == "no_returns"
    assert entries["TOOL"]["reasons"] == ["no_returns"]
    assert north["totals"]["returns"] == 12 and north["totals"]["damaged"] == 6
    assert north["totals"]["open_damaged"] == 1

    limited = category_damage_trend_report(store, START, END, limit=1)
    assert [e["category_code"] for e in limited["categories"]] == ["POWER"]
    assert limited["totals"]["damaged"] == 12

    single = category_damage_trend(store, "TOOL", START, END)
    assert single["rank"] == 2 and single["fleet_damaged"] == 12
    with raises_code(NotFoundError, "category_not_found"):
        category_damage_trend(store, "NOPE", START, END)

    rows = category_damage_trend_rows(category_damage_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["damaged"]) for row in rows) == 12
    assert sum(int(row["net_cents"]) for row in rows) == 474000
    assert rows[0]["category_code"] == "POWER" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        category_damage_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_damage_trend_rows({})


def test_cross_category_split_and_unattributed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    # AAA is POWER at SOUTH, BBB is TOOL at NORTH: the odd cents of
    # the house split land on the first line by depot, BBB.
    aaa = insert_asset(store, "AAA-1", south, power)
    bbb = insert_asset(store, "BBB-1", north, tool)
    insert_returned_rental(
        store,
        1,
        customer,
        [aaa, bbb],
        checked_out_at="2026-02-08T00:00:00Z",
        due_at="2026-02-10T00:00:00Z",
        deposit_held_cents=100000,
    )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    insert_charge(store, 1, "damage", -1001, "2026-02-20T00:00:00Z")
    for rental_id, asset in ((2, aaa), (3, bbb)):
        insert_returned_rental(
            store,
            rental_id,
            customer,
            [asset],
            checked_out_at="2026-03-08T00:00:00Z",
            due_at="2026-03-10T00:00:00Z",
            deposit_held_cents=50000,
        )
    # A line-less returned rental with its own damage charge.
    store.connection.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (4, ?, '2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', "
        "'fulfilled', '2026-02-01T00:00:00Z')",
        (customer,),
    )
    store.connection.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (4, 4, "
        "'2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', '2026-02-10T00:00:00Z', "
        "'returned', 0, '2026-02-08T00:00:00Z')"
    )
    insert_charge(store, 4, "damage", 777, "2026-02-10T00:00:00Z")
    store.connection.commit()

    report = category_damage_trend_report(store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report["categories"], "category_code")
    power_entry, tool_entry = entries["POWER"], entries["TOOL"]
    assert power_entry["returns"] == 2 and power_entry["lines"] == 2
    assert power_entry["damaged"] == 1 and power_entry["charges"] == 2
    assert power_entry["gross_cents"] == 5000 and power_entry["credits_cents"] == -500
    assert power_entry["net_cents"] == 4500 and power_entry["max_net_cents"] == 4500
    assert power_entry["direction"] == "insufficient_data"
    assert tool_entry["returns"] == 2 and tool_entry["damaged"] == 1
    assert tool_entry["gross_cents"] == 5001 and tool_entry["credits_cents"] == -501
    assert tool_entry["net_cents"] == 4500

    totals = report["totals"]
    # The shared hire is one fleet return, one per category.
    assert totals["returns"] == 4 and totals["attributed_returns"] == 4
    assert totals["damaged"] == 2 and totals["attributed_damaged"] == 2
    assert totals["unattributed_returns"] == 1 and totals["unattributed_damaged"] == 1
    assert totals["unattributed_net_cents"] == 777
    assert totals["charges"] == 3 and totals["attributed_charges"] == 4
    assert totals["gross_cents"] == 10778 and totals["gross_share_cents"] == 10001
    assert totals["credits_cents"] == -1001 and totals["credits_share_cents"] == -1001
    assert totals["net_cents"] == 9777 and totals["net_share_cents"] == 9000
    assert totals["net_share_cents"] + totals["unattributed_net_cents"] == 9777
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None
    assert report["months"][1]["unattributed_returns"] == 1


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = category_damage_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and early-March returns: POWER damaged 0+1, TOOL 2+1, of eight.
    assert report["totals"]["returns"] == 8 and report["totals"]["damaged"] == 4
    offset = category_damage_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = category_damage_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = category_damage_trend_report(store, START, END)
    assert report["categories"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["damage_rate_percent"] is None
    assert report["totals"]["fastest_worsening_category"] is None
    assert report["totals"]["highest_rate_category"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(category_damage_trend_report, store, START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        category_damage_trend_report(store, START, END, depot_code="NOPE")
