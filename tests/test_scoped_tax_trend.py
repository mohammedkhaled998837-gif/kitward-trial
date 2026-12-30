"""Category and depot tax trend: exact taxable months, flooring, split, reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    TAX_TREND_MONEY_KEYS,
    assert_direction_counts,
    assert_fields,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    month_field,
    offset_trend_report,
    partial_trend_report,
    raises_code,
)
from kitward.asset_tax_trend import asset_tax_trend_report
from kitward.category_tax_trend import (
    category_tax_trend,
    category_tax_trend_report,
    category_tax_trend_rows,
)
from kitward.depot_tax_trend import depot_tax_trend, depot_tax_trend_report, depot_tax_trend_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_tax_world
from trend_seeders import (
    assert_trend_limited,
    assert_trend_rows_refuse_foreign,
    assert_trend_single,
    scoped,
    trend_scopes,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)

SCOPES = trend_scopes(
    (category_tax_trend_report, category_tax_trend, category_tax_trend_rows),
    (depot_tax_trend_report, depot_tax_trend, depot_tax_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


@pytest.fixture()
def world(store: Store, scope: dict[str, Any]) -> Store:
    return seed_scoped_tax_world(store, scope["name"])


def test_exact_months_trend_and_ranking(world: Store, scope: dict[str, Any]) -> None:

    before = audit_count(world)
    report = scope["report"](world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report[scope["entries"]], scope["code"]) == scoped(
        scope, ["POWER", "TOOL", "EMPTYCAT"], ["NORTH", "SOUTH", "EAST", "EMPTY"]
    )
    entries = by_code(report[scope["entries"]], scope["code"])
    first = entries["POWER"] if scope["name"] == "category" else entries["NORTH"]
    assert first["rank"] == 1
    if scope["name"] == "depot":
        assert first["active"] is True
    assert first["registered_asset_count"] == 3
    if scope["name"] == "category":
        assert first["registered_depot_count"] == 1
        assert first["rental_count"] == 2
        assert first["charge_asset_count"] == 3
    else:
        assert first["charged_asset_count"] == 3
    assert month_field(first["months"], "gross_taxable_cents") == [21001, 20000, 32000, 41000]
    assert month_field(first["months"], "taxable_adjustments_cents") == [0, -1000, 0, 0]
    assert month_field(first["months"], "net_taxable_cents") == [21001, 19000, 32000, 41000]
    assert month_field(first["months"], "taxable_base_cents") == [21001, 19000, 32000, 41000]
    assert month_field(first["months"], "non_taxable_cents") == [1501, -500, 0, 0]
    assert month_field(first["months"], "charges_total_cents") == [22502, 18500, 32000, 41000]
    assert month_field(first["months"], "tax_cents") == [2100, 1900, 3200, 4100]
    assert month_field(first["months"], "total_with_tax_cents") == [24602, 20400, 35200, 45100]
    assert month_field(first["months"], "charge_count") == [7, 3, 2, 3]
    if scope["name"] == "depot":
        assert month_field(first["months"], "rental_count") == [2, 1, 1, 1]
    assert month_field(first["months"], "asset_count") == [3, 1, 1, 1]
    assert month_field(first["months"], "cumulative_tax_cents") == [2100, 4000, 7200, 11300]
    if scope["name"] == "category":
        assert first["months"][0]["share_of_scope_tax_percent"] == 34.43
        assert first["months"][1]["adjustment_rate_percent"] == 5.0
    else:
        assert month_field(first["months"], "change_percent") == [None, -9.52, 68.42, 28.13]
        assert first["months"][0]["share_of_scope_tax_percent"] == 29.58
    assert first["gross_taxable_cents"] == 114001
    assert first["taxable_adjustments_cents"] == -1000
    assert first["net_taxable_cents"] == 113001
    assert first["taxable_base_cents"] == 113001
    assert first["non_taxable_cents"] == 1001
    assert first["charges_total_cents"] == 114002
    assert first["tax_cents"] == 11300
    assert first["total_with_tax_cents"] == 125302
    assert first["charge_count"] == 15
    if scope["name"] == "category":
        assert first["taxable_charge_count"] == 10
        assert first["non_taxable_charge_count"] == 5
    assert first["rental_cents"] == 110001
    if scope["name"] == "category":
        assert first["late_cents"] == 1000
        assert first["damage_cents"] == 2000
    assert first["cleaning_cents"] == -1000
    if scope["name"] == "category":
        assert first["delivery_cents"] == 1000
    assert first["other_cents"] == 1001
    assert first["direction"] == "growing"
    assert first["slope_cents_per_month"] == 730.0
    assert first["momentum_cents"] == 3300
    assert first["momentum_percent"] == 82.5
    assert first["peak_month"] == "2026-04"
    assert first["peak_tax_cents"] == 4100
    assert first["share_of_scope_tax_percent"] == scoped(scope, 53.05, 50.67)
    assert first["effective_tax_rate_percent"] == 10.0
    assert first["average_tax_per_taxable_charge_cents"] == 1130.0
    assert first["tax_per_rental_cents"] == 5650.0
    if scope["name"] == "category":
        assert_fields(
            first,
            reasons=[
                "tax_growing",
                "adjustments_present",
                "non_taxable_present",
                "charges_after_retirement",
            ],
        )

        second = entries["TOOL"]
    else:
        assert first["floored_asset_month_count"] == 0
        assert first["reasons"] == ["tax_growing", "adjustments_present", "non_taxable_present"]

        second = entries["SOUTH"]
    assert second["rank"] == 2
    if scope["name"] == "category":
        assert second["registered_asset_count"] == 2
        assert second["rental_count"] == 2
        assert month_field(second["months"], "gross_taxable_cents") == [40000, 30000, 20000, 10000]
        assert month_field(second["months"], "taxable_adjustments_cents") == [0, 0, -5000, 0]
        assert month_field(second["months"], "net_taxable_cents") == [40000, 30000, 15000, 10000]
        # March base keeps SAW-1's 20000: IDLE-1's credit floors in its
        # own asset-month and shelters nothing.
        assert month_field(second["months"], "taxable_base_cents") == [40000, 30000, 20000, 10000]
    assert month_field(second["months"], "tax_cents") == [4000, 3000, 2000, 1000]
    if scope["name"] == "depot":
        # March net is SAW-1 20000 plus IDLE-1's -5000 credit, but the
        # base floors per asset-month, so March tax stays SAW-1's 2000.
        assert month_field(second["months"], "net_taxable_cents") == [40000, 30000, 15000, 10000]
        assert month_field(second["months"], "taxable_base_cents") == [40000, 30000, 20000, 10000]
    assert second["gross_taxable_cents"] == 100000
    if scope["name"] == "depot":
        assert second["taxable_adjustments_cents"] == -5000
    assert second["net_taxable_cents"] == 95000
    assert second["taxable_base_cents"] == 100000
    assert second["non_taxable_cents"] == 1000
    assert second["charges_total_cents"] == 96000
    assert second["tax_cents"] == 10000
    assert second["direction"] == "declining"
    assert second["slope_cents_per_month"] == -1000.0
    assert second["momentum_cents"] == -4000
    if scope["name"] == "category":
        assert second["share_of_scope_tax_percent"] == 46.95
        assert second["average_tax_per_taxable_charge_cents"] == 2000.0
    else:
        assert second["floored_asset_month_count"] == 1
    assert_fields(
        second,
        reasons=["tax_declining", "adjustments_present", "non_taxable_present", "base_floored"],
    )
    if scope["name"] == "category":
        empty = entries["EMPTYCAT"]
        assert empty["rank"] == 3
    else:
        east = entries["EAST"]
        assert east["rank"] == 3
        assert east["active"] is False
        assert east["registered_asset_count"] == 1
        assert east["taxable_base_cents"] == 10000
        assert east["tax_cents"] == 1000
        assert east["direction"] == "insufficient_data"
        assert east["reasons"] == ["single_active_month", "inactive_depot_charges"]

        empty = entries["EMPTY"]
        assert empty["rank"] == 4
    assert empty["registered_asset_count"] == 0
    assert empty["tax_cents"] == 0
    if scope["name"] == "category":
        assert empty["direction"] == "insufficient_data"
    assert empty["reasons"] == ["no_charges", scope["empty_reason"]]


def test_fleet_months_and_reconciliation(world: Store, scope: dict[str, Any]) -> None:

    report = scope["report"](world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "taxable_base_cents") == scoped(
        scope, [61001, 49000, 52000, 51000], [71001, 49000, 52000, 51000]
    )
    assert month_field(fleet, "tax_cents") == scoped(
        scope, [6100, 4900, 5200, 5100], [7100, 4900, 5200, 5100]
    )
    assert month_field(fleet, "unattributed_tax_cents") == [0, 778, 0, 0]
    if scope["name"] == "category":
        assert month_field(fleet, "rental_count") == [3, 2, 3, 2]
        assert month_field(fleet, "customer_count") == [1, 1, 1, 1]
        assert month_field(fleet, "asset_count") == [4, 2, 3, 2]
        assert month_field(fleet, scope["active_count"]) == [2, 2, 2, 2]
    else:
        assert month_field(fleet, "rental_count") == [4, 2, 3, 2]
        assert month_field(fleet, "asset_count") == [5, 2, 3, 2]
        assert month_field(fleet, scope["active_count"]) == [3, 2, 2, 2]
    totals = report["totals"]
    if scope["name"] == "category":
        assert totals[scope["count"]] == 3
        assert totals[scope["active_count"]] == 2
        assert totals[scope["top"]] == "POWER"
        assert totals["gross_taxable_cents"] == 214001
    else:
        assert totals[scope["count"]] == 4
        assert totals[scope["active_count"]] == 3
        assert totals[scope["top"]] == "NORTH"
        assert totals["floored_asset_month_count"] == 1
        assert totals["gross_taxable_cents"] == 224001
    assert totals["taxable_adjustments_cents"] == -6000
    if scope["name"] == "category":
        assert totals["net_taxable_cents"] == 208001
        # Base sums the floored asset-months, so it exceeds the net by
        # IDLE-1's floored March credit.
        assert totals["taxable_base_cents"] == 213001
    else:
        assert totals["net_taxable_cents"] == 218001
        # Base sums the floored asset-months, so it exceeds the net by
        # IDLE-1's floored March credit.
        assert totals["taxable_base_cents"] == 223001
    assert totals["non_taxable_cents"] == 2001
    assert totals["charges_total_cents"] == scoped(scope, 210002, 220002)
    assert totals["tax_cents"] == scoped(scope, 21300, 22300)
    assert totals["total_with_tax_cents"] == scoped(scope, 231302, 242302)
    assert totals["charge_count"] == scoped(scope, 21, 22)
    assert totals["window_charge_count"] == 21  # charge rows
    assert totals["window_rental_count"] == scoped(scope, 5, 6)
    assert totals["unattributed_taxable_base_cents"] == 7777
    assert totals["unattributed_tax_cents"] == 778
    assert totals["unattributed_charges_total_cents"] == scoped(scope, 8000, 7777)
    assert totals["out_of_scope_tax_cents"] == 0
    assert totals["window_net_taxable_cents"] == scoped(scope, 215778, 225778)
    assert totals["window_taxable_base_cents"] == scoped(scope, 220778, 230778)
    assert totals["window_tax_cents"] == scoped(scope, 22078, 23078)
    assert totals["window_charges_total_cents"] == scoped(scope, 218002, 227779)
    assert totals["window_total_with_tax_cents"] == scoped(scope, 240080, 250857)
    assert totals["rental_cents"] == scoped(scope, 210001, 220001)
    assert totals["cleaning_cents"] == -6000
    assert totals["other_cents"] == 2001
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=TAX_TREND_MONEY_KEYS
    )
    if scope["name"] == "category":
        assert_direction_counts(totals, growing=1, stable=0, declining=1, insufficient_data=1)
    else:
        assert_direction_counts(totals, growing=1, stable=0, declining=1, insufficient_data=2)
        # Depot tax is the asset report summed by home depot, exactly.
        assets = asset_tax_trend_report(world, START, END, tax_percent=10)["assets"]
        by_depot: dict[str, int] = {}
        for asset in assets:
            by_depot[asset[scope["code"]]] = (
                by_depot.get(asset[scope["code"]], 0) + asset["tax_cents"]
            )
        assert by_depot == {"NORTH": 11300, "SOUTH": 10000, "EAST": 1000}
    # Zero tax: totals with tax are the charges themselves.
    untaxed = scope["report"](world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_with_tax_cents"] == scoped(scope, 210002, 220002)


def test_filters_limit_single_and_rows(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        north = scope["report"](world, START, END, tax_percent=10, depot_code="NORTH")
        # Every category still appears; TOOL's lines are out of scope.
        assert month_field(north[scope["entries"]], scope["code"]) == ["POWER", "EMPTYCAT", "TOOL"]
        totals = north["totals"]
        assert totals["tax_cents"] == 11300
    else:
        power = scope["report"](world, START, END, tax_percent=10, category_code="POWER")
        totals = power["totals"]
        assert totals["tax_cents"] == 11300  # NORTH assets only
    assert totals["taxable_base_cents"] == 113001
    if scope["name"] == "category":
        assert totals[scope["active_count"]] == 1
        assert totals["out_of_scope_tax_cents"] == 10000
        assert totals["out_of_scope_charges_total_cents"] == 96000
        assert (
            totals["tax_cents"]
            + totals["unattributed_tax_cents"]
            + totals["out_of_scope_tax_cents"]
            == totals["window_tax_cents"]
            == 22078
        )
        second = scope["report"](world, START, END, tax_percent=10, category_code="TOOL")
        assert month_field(second[scope["entries"]], scope["code"]) == ["TOOL"]
        assert second[scope["entries"]][0]["rank"] == 2  # fleet rank kept
        assert second["totals"]["tax_cents"] == 21300  # totals cover all

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["POWER"],
            tax_percent=10,
            limit=1,
            totals={"tax_cents": 21300},
        )

        single = assert_trend_single(
            scope["trend"], world, "TOOL", START, END, "category", scope["code"], 2, tax_percent=10
        )
    else:
        assert totals["out_of_scope_tax_cents"] == 11000  # SOUTH + EAST
        assert totals["out_of_scope_taxable_base_cents"] == 110000
        assert totals["out_of_scope_charges_total_cents"] == 106000
        assert (
            totals["tax_cents"]
            + totals["unattributed_tax_cents"]
            + totals["out_of_scope_tax_cents"]
            == totals["window_tax_cents"]
            == 23078  # window tax never depends on the filter
        )
        south_only = scope["report"](world, START, END, tax_percent=10, depot_code="SOUTH")
        assert month_field(south_only[scope["entries"]], scope["code"]) == ["SOUTH"]
        assert south_only[scope["entries"]][0]["rank"] == 2  # fleet rank kept
        assert south_only["totals"]["tax_cents"] == 22300  # fleet totals kept

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["NORTH", "SOUTH"],
            tax_percent=10,
            limit=2,
            totals={"tax_cents": 22300},
        )

        single = assert_trend_single(
            scope["trend"], world, "EAST", START, END, "depot", scope["code"], 3, tax_percent=10
        )
    assert single["tax_percent"] == 10
    if scope["name"] == "category":
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "HEAVY", START, END)
    else:
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "WEST", START, END)

    rows = scope["rows"](scope["report"](world, START, END, tax_percent=10))
    assert len(rows) == scoped(scope, 12, 16)
    assert rows[0][scope["code"]] == scoped(scope, "POWER", "NORTH")
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["tax_cents"] == 2100
    assert sum(r["tax_cents"] for r in rows) == scoped(scope, 21300, 22300)
    assert sum(r["charges_total_cents"] for r in rows) == scoped(scope, 210002, 220002)
    assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])


def test_partial_months_offset_and_empty(
    tmp_path: Path, world: Store, scope: dict[str, Any]
) -> None:

    partial = partial_trend_report(scope["report"], world, tax_percent=10)
    # January charges fall before the window; February's count.
    assert partial["totals"]["window_taxable_base_cents"] == 56777
    assert partial["totals"]["window_tax_cents"] == 5678
    assert partial["totals"]["window_charges_total_cents"] == scoped(scope, 56500, 56277)
    assert partial["totals"]["window_charge_count"] == scoped(scope, 6, 5)
    offset = offset_trend_report(scope["report"], world, tax_percent=10)
    assert offset["totals"]["window_tax_cents"] == scoped(scope, 22078, 23078)

    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = scope["report"](fresh, START, END, tax_percent=10)
    finally:
        fresh.close()
    assert empty[scope["entries"]] == []
    assert empty["totals"]["tax_cents"] == 0
    assert empty["totals"]["window_charge_count"] == 0
    if scope["name"] == "depot":
        assert empty["totals"][scope["top"]] is None


def test_validation(world: Store, scope: dict[str, Any]) -> None:
    assert_trend_validation(
        scope["report"],
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        option=("tax_percent", (-1, 101, True, 1.5, "10", 10**5000)),
        broken_tz=True,
    )
    if scope["name"] == "category":
        with raises_code(NotFoundError, scope["cross_not_found"]):
            scope["report"](world, START, END, depot_code="EAST")
        with raises_code(NotFoundError, scope["not_found"]):
            scope["report"](world, START, END, category_code="HEAVY")
        with raises_code(ValidationError, "blank"):
            scope["report"](world, START, END, category_code="  ")
    else:
        with raises_code(NotFoundError, scope["not_found"]):
            scope["report"](world, START, END, depot_code="WEST")
        with raises_code(ValidationError, "blank"):
            scope["report"](world, START, END, depot_code="  ")
        with raises_code(NotFoundError, scope["cross_not_found"]):
            scope["report"](world, START, END, category_code="HEAVY")
