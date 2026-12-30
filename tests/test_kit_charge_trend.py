"""Kit charge trend: exact extras months, attribution and reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    CHARGE_TREND_MONEY_KEYS,
    assert_direction_counts,
    assert_month_fields,
    assert_payment_totals_reconcile,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    by_code,
    entry_codes,
    hire_span,
    insert_charge,
    month_field,
    offset_trend_report,
    partial_trend_report,
    raises_code,
    read_only,
    seed_kit_trend_registry,
    seed_monthly_charges,
)
from conftest import TREND_MAY_END as END
from conftest import TREND_START as START
from kitward.errors import NotFoundError
from kitward.kit_charge_trend import (
    kit_charge_trend,
    kit_charge_trend_report,
    kit_charge_trend_rows,
)
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single


@pytest.fixture()
def world(store: Store) -> Store:
    _power, customer, gen, drill, saw, loose = seed_kit_trend_registry(store)

    # Whole POWER-KIT hire: shares split evenly over GEN-1 and DRILL-1.
    hire_span(store, 1, customer, [gen, drill], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    seed_monthly_charges(store, 1, "rental", (20000, 20000, 20000, 20000))
    seed_monthly_charges(store, 1, "late", (2000, 4000, 6000, 8000), day=6)
    insert_charge(store, 1, "cleaning", -1000, "2026-02-07T09:00:00Z")  # credit
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

    hire_span(store, 2, customer, [saw], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    seed_monthly_charges(store, 2, "rental", (10000, 10000, 10000, 10000))
    seed_monthly_charges(store, 2, "late", (4000, 3000, 2000, 1000), day=6)

    # Partial POWER-KIT hire beside an unkitted asset, January only.
    hire_span(store, 3, customer, [gen, loose], "2026-01-03T09:00:00Z", "2026-01-09T09:00:00Z")
    insert_charge(store, 3, "rental", 10000, "2026-01-05T09:00:00Z")
    insert_charge(store, 3, "damage", 2000, "2026-01-06T09:00:00Z")
    insert_charge(store, 3, "other", 0, "2026-01-07T09:00:00Z")  # zero incidence

    # No lines: unattributed, never guessed onto a kit.
    hire_span(store, 4, customer, [], "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z")
    insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 4, "late", 777, "2026-02-06T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    with read_only(world):
        report = kit_charge_trend_report(world, START, END)
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    # Ranked by extras burden, not by net billed.
    assert entry_codes(report, "kits", "kit_code") == [
        "POWER-KIT",
        "GEN-KIT",
        "SAW-KIT",
        "EMPTY-KIT",
    ]
    kits = by_code(report["kits"], "kit_code")

    power = kits["POWER-KIT"]
    assert power["rank"] == 1
    assert power["components"] == 2
    assert power["component_codes"] == ["DRILL-1", "GEN-1"]
    assert power["empty"] is False
    assert power["unrentable_components"] == 0
    assert month_field(power["months"], "extras_cents") == [3000, 3000, 6000, 8000]
    assert month_field(power["months"], "rental_cents") == [25000, 20000, 20000, 20000]
    assert month_field(power["months"], "net_charges_cents") == [28000, 23000, 26000, 28000]
    assert month_field(power["months"], "gross_charges_cents") == [28000, 24000, 26000, 28000]
    assert month_field(power["months"], "credits_cents") == [0, 1000, 0, 0]
    # Incidences: two components per whole charge, one per partial.
    assert month_field(power["months"], "charge_count") == [7, 6, 4, 4]
    assert month_field(power["months"], "whole_charge_count") == [2, 3, 2, 2]
    assert month_field(power["months"], "partial_charge_count") == [3, 0, 0, 0]
    assert month_field(power["months"], "zero_count") == [1, 0, 0, 0]
    assert month_field(power["months"], "cumulative_extras_cents") == [3000, 6000, 12000, 20000]
    assert month_field(power["months"], "change_cents") == [None, 0, 3000, 2000]
    assert_month_fields(
        power["months"], trailing_3m_average_extras_cents=[None, None, 4000.0, 5666.67]
    )
    assert power["months"][1]["credit_rate_percent"] == 4.17
    assert power["months"][0]["share_of_attributed_extras_percent"] == 33.33
    assert power["gross_charges_cents"] == 106000
    assert power["credits_cents"] == 1000
    assert power["net_charges_cents"] == 105000
    assert power["rental_cents"] == 85000
    assert power["extras_cents"] == 20000
    assert power["charge_count"] == 21
    assert power["whole_charge_count"] == 9
    assert power["partial_charge_count"] == 3
    assert power["rental_count"] == 2
    assert power["customer_count"] == 1
    assert (power["rental_cents"], power["late_cents"], power["damage_cents"]) == (
        85000,
        20000,
        1000,
    )
    assert (power["cleaning_cents"], power["delivery_cents"], power["other_cents"]) == (-1000, 0, 0)
    assert (power["rental_charge_count"], power["late_charge_count"]) == (9, 8)
    assert (power["damage_charge_count"], power["cleaning_charge_count"]) == (1, 2)
    assert (power["delivery_charge_count"], power["other_charge_count"]) == (0, 1)
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 1800.0
    assert power["intercept_cents"] == 2300.0
    assert power["mean_monthly_extras_cents"] == 5000.0
    assert power["annualised_extras_run_rate_cents"] == 60000.0
    assert power["first_half_extras_cents"] == 6000
    assert power["second_half_extras_cents"] == 14000
    assert power["momentum_cents"] == 8000
    assert power["momentum_percent"] == 133.33
    assert power["peak_month"] == "2026-04"
    assert power["peak_extras_cents"] == 8000
    assert power["trough_month"] == "2026-01"
    assert power["growth_streak_months"] == 2
    assert power["share_of_attributed_extras_percent"] == 49.38
    assert power["credit_rate_percent"] == 0.94
    assert power["extras_share_of_net_percent"] == 19.05
    assert power["rental_share_of_net_percent"] == 80.95
    assert power["net_per_rental_cents"] == 52500.0
    assert power["extras_per_rental_cents"] == 10000.0
    assert power["extras_per_component_cents"] == 10000.0
    assert power["reasons"] == ["extras_rising", "damage_present", "late_present"]

    gen = kits["GEN-KIT"]  # the shared component counts here in full too
    assert gen["rank"] == 2
    assert month_field(gen["months"], "extras_cents") == [2000, 1500, 3000, 4000]
    assert gen["net_charges_cents"] == 55500
    assert gen["extras_cents"] == 10500
    assert gen["charge_count"] == 12
    assert gen["whole_charge_count"] == 12
    assert gen["partial_charge_count"] == 0
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 750.0
    assert gen["intercept_cents"] == 1500.0
    assert gen["share_of_attributed_extras_percent"] == 25.93
    assert gen["reasons"] == ["extras_rising", "damage_present", "late_present"]

    saw = kits["SAW-KIT"]
    assert saw["rank"] == 3
    assert saw["unrentable_components"] == 1
    assert month_field(saw["months"], "extras_cents") == [4000, 3000, 2000, 1000]
    assert saw["net_charges_cents"] == 50000
    assert saw["extras_cents"] == 10000
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -1000.0
    assert saw["momentum_cents"] == -4000
    assert saw["momentum_percent"] == -57.14
    assert saw["decline_streak_months"] == 3
    assert saw["share_of_attributed_extras_percent"] == 24.69
    assert saw["reasons"] == ["extras_falling", "late_present", "unrentable_component"]

    empty = kits["EMPTY-KIT"]
    assert empty["empty"] is True
    assert empty["extras_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["net_per_rental_cents"] is None
    assert empty["extras_per_component_cents"] is None
    assert empty["reasons"] == ["no_charges", "empty"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = kit_charge_trend_report(world, START, END)
    fleet = report["fleet_months"]
    # Attributed fleet double-counts the shared GEN-1 by design.
    assert month_field(fleet, "extras_cents") == [9000, 7500, 11000, 13000]
    assert month_field(fleet, "net_charges_cents") == [59000, 47500, 51000, 53000]
    assert month_field(fleet, "distinct_extras_cents") == [7000, 6000, 8000, 9000]
    assert month_field(fleet, "distinct_net_charges_cents") == [42000, 36000, 38000, 39000]
    assert month_field(fleet, "unkitted_extras_cents") == [1000, 0, 0, 0]
    assert month_field(fleet, "unkitted_net_charges_cents") == [6000, 0, 0, 0]
    assert month_field(fleet, "unattributed_extras_cents") == [0, 777, 0, 0]
    assert month_field(fleet, "unattributed_net_charges_cents") == [0, 8554, 0, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_kit_count") == [3, 3, 3, 3]
    assert fleet[-1]["cumulative_extras_cents"] == 40500
    totals = report["totals"]
    assert totals["kit_count"] == 4
    assert totals["active_kit_count"] == 3
    assert totals["empty_kits"] == 1
    assert totals["month_count"] == 4
    assert totals["highest_extras_kit"] == "POWER-KIT"
    assert totals["gross_charges_cents"] == 212000
    assert totals["credits_cents"] == 1500
    assert totals["net_charges_cents"] == 210500
    assert totals["rental_cents"] == 170000
    assert totals["extras_cents"] == 40500
    assert totals["distinct_net_charges_cents"] == 155000
    assert totals["distinct_extras_cents"] == 30000
    assert totals["unkitted_net_charges_cents"] == 6000
    assert totals["unkitted_extras_cents"] == 1000
    assert totals["unattributed_net_charges_cents"] == 8554
    assert totals["unattributed_extras_cents"] == 777
    assert totals["window_gross_charges_cents"] == 170554
    assert totals["window_credits_cents"] == 1000
    assert totals["window_net_charges_cents"] == 169554
    assert totals["window_rental_cents"] == 137777
    assert totals["window_extras_cents"] == 31777
    assert totals["window_charge_count"] == 22
    assert totals["window_rental_count"] == 4
    assert_payment_totals_reconcile(
        totals, "distinct_", "unkitted_", "unattributed_", keys=CHARGE_TREND_MONEY_KEYS
    )
    assert_direction_counts(totals, growing=2, stable=0, declining=1, insufficient_data=1)


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = kit_charge_trend_report(world, START, END, kit_code="SAW-KIT")
    assert entry_codes(filtered, "kits", "kit_code") == ["SAW-KIT"]
    assert filtered["kits"][0]["rank"] == 3  # fleet rank kept
    assert filtered["totals"]["extras_cents"] == 40500  # totals cover all

    assert_trend_limited(
        kit_charge_trend_report,
        world,
        START,
        END,
        "kits",
        "kit_code",
        ["POWER-KIT", "GEN-KIT"],
        limit=2,
        count_field="kit_count",
        count=2,
        totals={"extras_cents": 40500},
    )

    assert_trend_single(
        kit_charge_trend,
        world,
        "GEN-KIT",
        START,
        END,
        "kit",
        "kit_code",
        2,
        totals={"extras_cents": 40500},
    )
    with raises_code(NotFoundError, "kit_not_found"):
        kit_charge_trend(world, "NOPE-KIT", START, END)

    rows = kit_charge_trend_rows(kit_charge_trend_report(world, START, END))
    assert len(rows) == 16
    assert rows[0]["kit_code"] == "POWER-KIT"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["extras_cents"] == 3000
    assert sum(r["extras_cents"] for r in rows) == 40500
    assert sum(r["net_charges_cents"] for r in rows) == 210500
    assert_trend_rows_refuse_foreign(kit_charge_trend_rows, "kits", "kit_code", "X")


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = partial_trend_report(kit_charge_trend_report, world)
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    # January charges on the 5th-7th fall before the window; February's count.
    assert partial["totals"]["window_net_charges_cents"] == 44554
    assert partial["totals"]["window_extras_cents"] == 6777
    offset = offset_trend_report(kit_charge_trend_report, world)
    assert offset["totals"]["window_net_charges_cents"] == 169554
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = kit_charge_trend_report(fresh, START, END)
    finally:
        fresh.close()
    assert empty["kits"] == []
    assert empty["totals"]["extras_cents"] == 0
    assert empty["totals"]["window_net_charges_cents"] == 0
    assert empty["totals"]["highest_extras_kit"] is None
    assert month_field(empty["fleet_months"], "extras_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        kit_charge_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        filters={"kit_code": "NOPE-KIT"},
        broken_tz=True,
    )
