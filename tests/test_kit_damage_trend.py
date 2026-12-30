"""Kit damage trend over calendar months, exact."""

from __future__ import annotations

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    by_code,
    entry_codes,
    hire_span,
    insert_charge,
    insert_still_out_hire,
    month_field,
    read_only,
    seed_monthly_damage_hires,
    seed_trend_registry,
    trend_world,
)
from kitward.kit_damage_trend import (
    kit_damage_trend,
    kit_damage_trend_report,
    kit_damage_trend_rows,
)
from kitward.store import Store
from trend_seeders import assert_trend_unknown

A_DAMAGED = (0, 0, 1, 1, 2, 2)
SAW_DAMAGED = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    """KIT-A is GEN-1 + DRILL-1 hired whole; KIT-B is SAW-1 + DRILL-1.

    Two whole A hires a month, damaged on the A pattern at 600.00
    gross, and two saw-only hires a month, damaged on the mirror
    pattern at 200.00. B is touched by both through the drill, so
    it sees four returns and two damaged every month, never whole.
    The March A incident is credited 60.00 in August. Claims sit on
    the generator (200.00) and the drill (100.00). One whole A hire
    is still out at the window end with 700.00 damage charged.
    """
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER",),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("DRILL-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "POWER")),
        (("KIT-A", ("GEN-1", "DRILL-1")), ("KIT-B", ("SAW-1", "DRILL-1")), ("KIT-EMPTY", ())),
    )
    _north, _south, customer, gen, drill, saw = (
        ids["NORTH"],
        ids["SOUTH"],
        ids["CUST-1"],
        ids["GEN-1"],
        ids["DRILL-1"],
        ids["SAW-1"],
    )
    march_a = seed_monthly_damage_hires(
        store,
        customer,
        [gen, drill],
        saw,
        first_damaged=A_DAMAGED,
        second_damaged=SAW_DAMAGED,
        first_gross_cents=60000,
        second_gross_cents=20000,
    )
    insert_charge(store, march_a, "damage", -6000, "2026-08-01T00:00:00Z")
    for asset_id, claimed in ((gen, 20000), (drill, 10000)):
        store.connection.execute(
            "INSERT INTO claims(rental_id, asset_id, claimed_cents, created_at) "
            "VALUES (?, ?, ?, '2026-03-15T00:00:00Z')",
            (march_a, asset_id, claimed),
        )
    insert_still_out_hire(store, customer, [gen, drill])
    insert_charge(store, 900, "damage", 70000, "2026-06-25T00:00:00Z")
    store.connection.commit()


world = trend_world(seed_world)


def test_worsening_kit_and_shared_component_exact(world: Store) -> None:
    with read_only(world):
        report = kit_damage_trend_report(world, START, END)
    entries = by_code(report["kits"], "kit_code")
    kit_a, kit_b, empty = entries["KIT-A"], entries["KIT-B"], entries["KIT-EMPTY"]

    assert_month_fields(kit_a["months"], damage_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0])
    assert kit_a["returns"] == 12 and kit_a["damaged"] == 6 and kit_a["undamaged"] == 6
    assert kit_a["whole_returns"] == 12 and kit_a["partial_returns"] == 0
    assert kit_a["whole_damaged"] == 6 and kit_a["partial_damaged"] == 0
    assert kit_a["damage_rate_percent"] == 50.0
    assert kit_a["slope_points_per_month"] == 22.86
    assert kit_a["intercept_percent"] == -7.14
    assert kit_a["direction"] == "strong_worsening"
    assert kit_a["first_half_rate_percent"] == 16.67
    assert kit_a["second_half_rate_percent"] == 83.33
    assert kit_a["half_rate_change_points"] == 66.67
    assert kit_a["recent_momentum_points"] == 66.67
    assert kit_a["peak_month"] == "2026-05" and kit_a["trough_month"] == "2026-01"
    assert kit_a["longest_damage_streak"] == 4 and kit_a["longest_clean_streak"] == 2
    # Six damaged whole hires at 600.00, March credited 60.00 later.
    assert kit_a["charges"] == 7
    assert kit_a["gross_cents"] == 360000 and kit_a["credits_cents"] == -6000
    assert kit_a["net_cents"] == 354000
    assert kit_a["mean_gross_cents"] == 60000 and kit_a["max_gross_cents"] == 60000
    assert kit_a["max_net_cents"] == 60000 and kit_a["severe"] == 6
    assert kit_a["claims"] == 2 and kit_a["claimed_cents"] == 30000
    assert kit_a["open_damaged"] == 1 and kit_a["open_net_cents"] == 70000
    assert_fields(
        kit_a,
        reasons=[
            "rate_worsening",
            "high_damage_rate",
            "severe_damage",
            "credits_present",
            "open_damage",
        ],
    )

    # B sees both hire streams through the drill: flat half damaged,
    # collecting the drill's 300.00 share of each A incident.
    assert kit_b["returns"] == 24 and kit_b["damaged"] == 12
    assert kit_b["whole_returns"] == 0 and kit_b["partial_returns"] == 24
    assert kit_b["whole_damaged"] == 0 and kit_b["partial_damaged"] == 12
    assert month_field(kit_b["months"], "damage_rate_percent") == [50.0] * 6
    assert kit_b["slope_points_per_month"] == 0.0 and kit_b["direction"] == "stable"
    assert kit_b["charges"] == 13
    assert kit_b["gross_cents"] == 300000 and kit_b["credits_cents"] == -3000
    assert kit_b["net_cents"] == 297000
    assert kit_b["mean_gross_cents"] == 25000 and kit_b["max_gross_cents"] == 30000
    assert kit_b["severe"] == 0
    assert kit_b["claims"] == 1 and kit_b["claimed_cents"] == 10000
    assert kit_b["share_of_damaged_percent"] == 66.67 and kit_b["rank"] == 1
    assert kit_b["open_damaged"] == 1 and kit_b["open_net_cents"] == 35000
    assert kit_b["reasons"] == ["high_damage_rate", "credits_present", "never_whole", "open_damage"]
    assert kit_a["rank"] == 2 and kit_a["share_of_damaged_percent"] == 33.33

    assert empty["direction"] == "no_returns"
    assert empty["reasons"] == ["no_returns", "empty"]
    assert empty["damage_rate_percent"] is None and empty["mean_gross_cents"] is None
    assert empty["months"][0]["damage_rate_percent"] is None

    totals = report["totals"]
    assert totals["returns"] == 36 and totals["distinct_returns"] == 24
    assert totals["damaged"] == 18 and totals["distinct_damaged"] == 12
    assert totals["damage_rate_percent"] == 50.0
    assert totals["charges"] == 20
    assert totals["gross_cents"] == 660000 and totals["credits_cents"] == -9000
    assert totals["net_cents"] == 651000 and totals["severe"] == 6
    assert totals["claims"] == 3 and totals["claimed_cents"] == 40000
    assert totals["open_damaged"] == 2 and totals["distinct_open_damaged"] == 1
    assert totals["open_net_cents"] == 105000
    assert totals["fleet_direction"] == "strong_worsening"
    assert totals["fleet_slope_points_per_month"] == 7.62
    assert totals["fastest_worsening_kit"] == "KIT-A"
    assert totals["highest_rate_kit"] == "KIT-B"
    assert_count_values(totals, "direction_counts", strong_worsening=1, stable=1, no_returns=1)
    assert month_field(report["months"], "returns") == [6] * 6
    assert month_field(report["months"], "distinct_returns") == [4] * 6
    assert month_field(report["months"], "damaged") == [2, 2, 3, 3, 4, 4]
    assert all(month_field(report["months"], "complete"))


def test_filter_limit_single_and_rows(world: Store) -> None:
    only = kit_damage_trend_report(world, START, END, kit_code="KIT-A")
    assert entry_codes(only, "kits", "kit_code") == ["KIT-A"]
    assert only["kits"][0]["rank"] == 2
    assert only["totals"]["returns"] == 36 and only["totals"]["damaged"] == 18
    limited = kit_damage_trend_report(world, START, END, limit=1)
    assert entry_codes(limited, "kits", "kit_code") == ["KIT-B"]
    assert limited["totals"]["damaged"] == 18

    single = kit_damage_trend(world, "KIT-A", START, END)
    assert single["rank"] == 2 and single["fleet_damaged"] == 18
    assert_trend_unknown(
        world,
        START,
        END,
        "NOPE",
        single=kit_damage_trend,
        entity="kit",
        report=kit_damage_trend_report,
        filters=("kit",),
    )

    rows = kit_damage_trend_rows(kit_damage_trend_report(world, START, END))
    assert len(rows) == 18
    assert_rows_sum(rows, "damaged", 18)
    assert_rows_sum(rows, "net_cents", 651000)
    assert rows[0]["kit_code"] == "KIT-B" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(kit_damage_trend_rows, "kits", "kit_code", "X")


def test_odd_cent_split_fully_credited_and_retired_component(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER",),
        ("CUST-1",),
        (("AAA-1", "NORTH", "POWER"), ("BBB-1", "SOUTH", "POWER", "retired")),
        (("KIT-X", ("AAA-1", "BBB-1")),),
    )
    customer, first, second = ids["CUST-1"], ids["AAA-1"], ids["BBB-1"]
    # Whole hire damaged 100.01 in February, credited in full later:
    # the incident still counts, net exactly zero.
    hire_span(
        store, 1, customer, [second, first], "2026-02-08T00:00:00Z", "2026-02-10T00:00:00Z", 100000
    )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    insert_charge(store, 1, "damage", -10001, "2026-05-01T00:00:00Z")
    hire_span(store, 2, customer, [first], "2026-03-08T00:00:00Z", "2026-03-10T00:00:00Z", 50000)
    store.connection.commit()

    report = kit_damage_trend_report(store, START, "2026-04-01T00:00:00Z")
    kit = by_code(report["kits"], "kit_code")["KIT-X"]
    assert kit["returns"] == 2 and kit["damaged"] == 1 and kit["undamaged"] == 1
    assert kit["whole_returns"] == 1 and kit["partial_returns"] == 1
    assert kit["whole_damaged"] == 1 and kit["partial_damaged"] == 0
    assert kit["charges"] == 2
    assert kit["gross_cents"] == 10001 and kit["credits_cents"] == -10001
    assert kit["net_cents"] == 0 and kit["mean_gross_cents"] == 10001
    assert kit["direction"] == "insufficient_data"
    assert kit["unrentable_components"] == 1
    assert_fields(
        kit, reasons=["credits_present", "fully_credited", "no_claims", "unrentable_component"]
    )
    assert report["totals"]["distinct_returns"] == 2
    assert report["totals"]["net_cents"] == 0
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    # February and early-March returns, kit-attributed: A 4 returns
    # 1 damaged, B 8 returns 4 damaged; distinct rentals 8, damaged 4.
    assert_partial_offset_totals(
        kit_damage_trend_report,
        world,
        START,
        END,
        returns=12,
        damaged=5,
        distinct_returns=8,
        distinct_damaged=4,
    )


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        kit_damage_trend_report,
        store,
        START,
        END,
        "kits",
        returns=0,
        damage_rate_percent=None,
        fastest_worsening_kit=None,
        highest_rate_kit=None,
    )


def test_validation(store: Store) -> None:
    assert_trend_validation(kit_damage_trend_report, store, START, END)
