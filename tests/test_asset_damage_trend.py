"""Asset damage trend over calendar months, exact."""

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
from kitward.asset_damage_trend import (
    asset_damage_trend,
    asset_damage_trend_report,
    asset_damage_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
GEN_DAMAGED = (0, 0, 1, 1, 2, 2)
SAW_DAMAGED = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    first_gen_damage = seed_monthly_damage_hires(
        store,
        customer,
        gen,
        saw,
        first_damaged=GEN_DAMAGED,
        second_damaged=SAW_DAMAGED,
        first_gross_cents=60000,
        second_gross_cents=20000,
    )
    # A later credit against the first generator incident (March).
    insert_charge(store, first_gen_damage, "damage", -6000, "2026-08-01T00:00:00Z")
    # One generator hire still out at the window end, damage charged.
    insert_still_out_hire(store, customer, [gen])
    insert_charge(store, 900, "damage", 70000, "2026-06-19T00:00:00Z")
    store.connection.commit()


def test_worsening_and_improving_assets_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = asset_damage_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["severe_net_cents"] == 50000
    entries = by_code(report["assets"], "asset_code")
    gen, saw, idle = entries["GEN-1"], entries["SAW-1"], entries["IDLE-1"]

    assert month_field(gen["months"], "damage_rate_percent") == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert gen["returns"] == 12 and gen["damaged"] == 6 and gen["clean"] == 6
    assert gen["damage_rate_percent"] == 50.0
    assert gen["slope_points_per_month"] == 22.86
    assert gen["intercept_percent"] == -7.14
    assert gen["direction"] == "strong_worsening"
    assert gen["first_half_rate_percent"] == 16.67
    assert gen["second_half_rate_percent"] == 83.33
    assert gen["half_rate_change_points"] == 66.67
    assert gen["recent_momentum_points"] == 66.67
    assert gen["peak_month"] == "2026-05" and gen["peak_rate_percent"] == 100.0
    assert gen["trough_month"] == "2026-01" and gen["trough_rate_percent"] == 0.0
    assert gen["longest_damage_streak"] == 4 and gen["longest_clean_streak"] == 2
    assert gen["gross_cents"] == 360000 and gen["credits_cents"] == -6000
    assert gen["net_cents"] == 354000 and gen["charges"] == 7
    assert gen["average_net_per_damaged_cents"] == 59000.0
    assert gen["average_net_per_return_cents"] == 29500.0
    assert gen["max_net_cents"] == 60000 and gen["severe"] == 6
    assert gen["share_of_damaged_percent"] == 50.0
    assert gen["share_of_net_percent"] == 74.68 and gen["rank"] == 1
    assert gen["open_damaged"] == 1 and gen["open_net_cents"] == 70000
    assert gen["months"][2]["net_cents"] == 54000
    assert gen["reasons"] == [
        "rate_worsening",
        "high_damage_rate",
        "severe_damage",
        "credits_present",
        "open_damage",
    ]

    assert saw["slope_points_per_month"] == -22.86
    assert saw["direction"] == "strong_improvement"
    assert saw["half_rate_change_points"] == -66.67
    assert saw["gross_cents"] == 120000 and saw["net_cents"] == 120000
    assert saw["credits_cents"] == 0 and saw["severe"] == 0
    assert saw["open_damaged"] == 0
    assert saw["reasons"] == ["rate_improving", "high_damage_rate"]

    assert idle["direction"] == "no_returns" and idle["reasons"] == ["no_returns"]
    assert idle["damage_rate_percent"] is None
    assert idle["average_net_per_damaged_cents"] is None
    assert idle["share_of_net_percent"] == 0.0
    assert idle["months"][0]["damage_rate_percent"] is None

    totals = report["totals"]
    assert totals["returns"] == 24 and totals["damaged"] == 12 and totals["clean"] == 12
    assert totals["damage_rate_percent"] == 50.0
    assert totals["gross_cents"] == 480000 and totals["credits_cents"] == -6000
    assert totals["net_cents"] == 474000 and totals["severe"] == 6
    assert totals["open_damaged"] == 1 and totals["open_net_cents"] == 70000
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_asset"] == "GEN-1"
    assert totals["highest_rate_asset"] == "GEN-1"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_returns"] == 1
    assert month_field(report["months"], "damage_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_filters_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = asset_damage_trend_report(store, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "IDLE-1"]
    assert north["totals"]["returns"] == 12 and north["totals"]["damaged"] == 6
    assert north["totals"]["net_cents"] == 354000
    tool = asset_damage_trend_report(store, START, END, category_code="TOOL")
    assert [e["asset_code"] for e in tool["assets"]] == ["SAW-1"]
    limited = asset_damage_trend_report(store, START, END, limit=1)
    assert [e["asset_code"] for e in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["damaged"] == 12

    single = asset_damage_trend(store, "SAW-1", START, END)
    assert single["rank"] == 2 and single["fleet_damaged"] == 12
    with raises_code(NotFoundError, "asset_not_found"):
        asset_damage_trend(store, "NOPE-1", START, END)

    rows = asset_damage_trend_rows(asset_damage_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["damaged"]) for row in rows) == 12
    assert sum(int(row["net_cents"]) for row in rows) == 474000
    assert rows[0]["asset_code"] == "GEN-1" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        asset_damage_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_damage_trend_rows({})


def test_shared_hire_splits_by_depot_then_asset_and_fully_credited(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    # AAA is homed south, BBB north: the remainder lands on BBB,
    # first by depot then asset code, not first by asset code.
    first = insert_asset(store, "AAA-1", south, category)
    second = insert_asset(store, "BBB-1", north, category)
    third = insert_asset(store, "CCC-1", north, category)
    insert_returned_rental(
        store,
        1,
        customer,
        [first, second],
        checked_out_at="2026-02-08T00:00:00Z",
        due_at="2026-02-10T00:00:00Z",
        deposit_held_cents=100000,
    )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    insert_charge(store, 1, "damage", -1001, "2026-02-12T00:00:00Z")
    # CCC damaged in March, then credited in full.
    insert_returned_rental(
        store,
        2,
        customer,
        [third],
        checked_out_at="2026-03-08T00:00:00Z",
        due_at="2026-03-10T00:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 2, "damage", 5000, "2026-03-10T00:00:00Z")
    insert_charge(store, 2, "damage", -5000, "2026-03-15T00:00:00Z")
    store.connection.commit()

    report = asset_damage_trend_report(store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report["assets"], "asset_code")
    aaa, bbb, ccc = entries["AAA-1"], entries["BBB-1"], entries["CCC-1"]
    assert aaa["gross_cents"] == 5000 and aaa["credits_cents"] == -500
    assert aaa["net_cents"] == 4500 and aaa["damaged"] == 1
    assert bbb["gross_cents"] == 5001 and bbb["credits_cents"] == -501
    assert bbb["net_cents"] == 4500 and bbb["damaged"] == 1
    assert aaa["direction"] == "insufficient_data"
    assert ccc["damaged"] == 1 and ccc["net_cents"] == 0
    assert ccc["reasons"] == ["fully_credited"]
    assert report["totals"]["returns"] == 3 and report["totals"]["damaged"] == 3
    assert report["totals"]["net_cents"] == 9000
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = asset_damage_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and early-March returns: GEN damaged 0+1, SAW 2+1, of eight.
    assert report["totals"]["returns"] == 8 and report["totals"]["damaged"] == 4
    offset = asset_damage_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = asset_damage_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = asset_damage_trend_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["damage_rate_percent"] is None
    assert report["totals"]["fastest_worsening_asset"] is None
    assert report["totals"]["highest_rate_asset"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(asset_damage_trend_report, store, START, END)
    seed_world(store)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_damage_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_damage_trend_report(store, START, END, category_code="NOPE")
