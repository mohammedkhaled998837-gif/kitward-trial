"""Asset damage trend over calendar months, exact."""

from __future__ import annotations

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation_seeded,
    by_code,
    entry_codes,
    hire_span,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_still_out_hire,
    month_field,
    raises_code,
    read_only,
    seed_monthly_damage_hires,
    seed_trend_registry,
    trend_world,
)
from kitward.asset_damage_trend import (
    asset_damage_trend,
    asset_damage_trend_report,
    asset_damage_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store

GEN_DAMAGED = (0, 0, 1, 1, 2, 2)
SAW_DAMAGED = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "TOOL"),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "TOOL"), ("IDLE-1", "NORTH", "POWER")),
    )
    _north, _south, _tool, customer, gen, saw = (
        ids["NORTH"],
        ids["SOUTH"],
        ids["TOOL"],
        ids["CUST-1"],
        ids["GEN-1"],
        ids["SAW-1"],
    )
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


world = trend_world(seed_world)


def test_worsening_and_improving_assets_exact(world: Store) -> None:
    with read_only(world):
        report = asset_damage_trend_report(world, START, END)
    assert report["severe_net_cents"] == 50000
    entries = by_code(report["assets"], "asset_code")
    gen, saw, idle = entries["GEN-1"], entries["SAW-1"], entries["IDLE-1"]

    assert month_field(gen["months"], "damage_rate_percent") == [0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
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
    assert_fields(
        gen,
        reasons=[
            "rate_worsening",
            "high_damage_rate",
            "severe_damage",
            "credits_present",
            "open_damage",
        ],
    )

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
    assert_count_values(
        totals, "direction_counts", strong_worsening=1, strong_improvement=1, no_returns=1
    )
    assert month_field(report["months"], "damage_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_damage_trend_report(world, START, END, depot_code="NORTH")
    assert entry_codes(north, "assets", "asset_code") == ["GEN-1", "IDLE-1"]
    assert north["totals"]["returns"] == 12 and north["totals"]["damaged"] == 6
    assert north["totals"]["net_cents"] == 354000
    tool = asset_damage_trend_report(world, START, END, category_code="TOOL")
    assert entry_codes(tool, "assets", "asset_code") == ["SAW-1"]
    limited = asset_damage_trend_report(world, START, END, limit=1)
    assert entry_codes(limited, "assets", "asset_code") == ["GEN-1"]
    assert limited["totals"]["damaged"] == 12

    single = asset_damage_trend(world, "SAW-1", START, END)
    assert single["rank"] == 2 and single["fleet_damaged"] == 12
    with raises_code(NotFoundError, "asset_not_found"):
        asset_damage_trend(world, "NOPE-1", START, END)

    rows = asset_damage_trend_rows(asset_damage_trend_report(world, START, END))
    assert len(rows) == 18
    assert_rows_sum(rows, "damaged", 12)
    assert_rows_sum(rows, "net_cents", 474000)
    assert rows[0]["asset_code"] == "GEN-1" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(asset_damage_trend_rows, "assets", "asset_code", "X")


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
    hire_span(
        store, 1, customer, [first, second], "2026-02-08T00:00:00Z", "2026-02-10T00:00:00Z", 100000
    )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    insert_charge(store, 1, "damage", -1001, "2026-02-12T00:00:00Z")
    # CCC damaged in March, then credited in full.
    hire_span(store, 2, customer, [third], "2026-03-08T00:00:00Z", "2026-03-10T00:00:00Z", 50000)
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


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    # February and early-March returns: GEN damaged 0+1, SAW 2+1, of eight.
    assert_partial_offset_totals(asset_damage_trend_report, world, START, END, returns=8, damaged=4)


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        asset_damage_trend_report,
        store,
        START,
        END,
        "assets",
        returns=0,
        damage_rate_percent=None,
        fastest_worsening_asset=None,
        highest_rate_asset=None,
    )


def test_validation(store: Store) -> None:
    assert_trend_validation_seeded(
        asset_damage_trend_report, store, START, END, seed_world, "depot", "category"
    )
