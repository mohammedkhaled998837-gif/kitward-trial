"""Category and depot payment trend: exact cash months, split, slope, reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    assert_month_fields,
    assert_payment_fleet_reconciliation,
    assert_trend_validation,
    audit_count,
    by_code,
    entry_codes,
    month_field,
    offset_trend_report,
    partial_trend_report,
    raises_code,
)
from kitward.category_payment_trend import (
    category_payment_trend,
    category_payment_trend_report,
    category_payment_trend_rows,
)
from kitward.depot_payment_trend import (
    depot_payment_trend,
    depot_payment_trend_report,
    depot_payment_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_payment_world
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
    (category_payment_trend_report, category_payment_trend, category_payment_trend_rows),
    (depot_payment_trend_report, depot_payment_trend, depot_payment_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


@pytest.fixture()
def world(store: Store, scope: dict[str, Any]) -> Store:
    return seed_scoped_payment_world(store, scope["name"])


def test_exact_months_trend_and_ranking(world: Store, scope: dict[str, Any]) -> None:

    before = audit_count(world)
    report = scope["report"](world, START, END)
    assert audit_count(world) == before  # read-only
    assert_month_fields(report["months"], month=["2026-01", "2026-02", "2026-03", "2026-04"])
    assert all(month_field(report["months"], "complete"))
    if scope["name"] == "category":
        assert entry_codes(report, scope["entries"], scope["code"]) == [
            "POWER",
            "TOOL",
            "unattributed",
            "EMPTY",
            "LIFT",
        ]
    else:
        assert entry_codes(report, scope["entries"], scope["code"]) == [
            "NORTH",
            "SOUTH",
            "unattributed",
            "EAST",
            "WEST",
        ]
    entries = by_code(report[scope["entries"]], scope["code"])
    first = entries["POWER"] if scope["name"] == "category" else entries["NORTH"]
    assert first["rank"] == 1
    if scope["name"] == "depot":
        assert first["active"] is True
    assert first["fleet_assets"] == 3
    assert first["rentable_assets"] == 2
    assert month_field(first["months"], "net_cash_cents") == [20001, 15000, 30000, 40000]
    assert month_field(first["months"], "payments_cents") == [20001, 20000, 30000, 40000]
    assert month_field(first["months"], "refunds_cents") == [0, 5000, 0, 0]
    # Write-off and deposit custody sit beside cash, never inside it.
    assert month_field(first["months"], "writeoff_cents") == [0, 0, 7000, 0]
    assert month_field(first["months"], "deposit_cents") == [50000, 0, 0, 0]
    assert month_field(first["months"], "deposit_refund_cents") == [0, 0, 0, 50000]
    assert month_field(first["months"], "settlement_count") == [2, 2, 1, 1]
    assert month_field(first["months"], "rental_count") == [2, 1, 1, 1]
    assert_month_fields(first["months"], cumulative_net_cash_cents=[20001, 35001, 65001, 105001])
    assert first["months"][1]["refund_rate_percent"] == 25.0
    assert first["payments_cents"] == 110001
    assert first["refunds_cents"] == 5000
    assert first["net_cash_cents"] == 105001
    assert first["writeoff_cents"] == 7000
    assert first["deposit_cents"] == 50000
    assert first["deposit_refund_cents"] == 50000
    assert first["settlement_count"] == 6
    assert first["rental_count"] == 2
    assert first["customer_count"] == 1
    assert first["methods"] == {"": 85001, "card": 20000}
    assert first["direction"] == "growing"
    assert first["slope_cents_per_month"] == 7499.7
    assert first["intercept_cents"] == 15000.7
    assert first["mean_monthly_net_cash_cents"] == 26250.25
    assert first["first_half_net_cash_cents"] == 35001
    assert first["second_half_net_cash_cents"] == 70000
    assert first["momentum_cents"] == 34999
    assert first["momentum_percent"] == 99.99
    assert first["peak_month"] == "2026-04"
    assert first["trough_month"] == "2026-02"
    assert first["share_of_scope_net_cash_percent"] == 51.22
    assert first["refund_rate_percent"] == 4.55
    assert first["net_cash_per_rental_cents"] == 52500.5
    assert first["net_cash_per_rentable_asset_cents"] == 52500.5
    assert first["reasons"] == ["writeoffs_present"]
    second = entries["TOOL"] if scope["name"] == "category" else entries["SOUTH"]
    assert second["rank"] == 2
    assert second["fleet_assets"] == scoped(scope, 3, 2)
    assert second["rentable_assets"] == 2
    assert month_field(second["months"], "net_cash_cents") == [40000, 30000, 20000, 10000]
    assert second["net_cash_cents"] == 100000
    assert second["methods"] == {"": 100000}
    assert second["direction"] == "declining"
    assert second["slope_cents_per_month"] == -10000.0
    assert second["momentum_cents"] == -40000
    assert second["share_of_scope_net_cash_percent"] == 48.78
    assert second["net_cash_per_rentable_asset_cents"] == 50000.0
    assert second["reasons"] == ["declining_cash"]

    stray = entries["unattributed"]
    assert stray["rank"] == 3
    assert month_field(stray["months"], "net_cash_cents") == [0, 7777, 2556, 0]
    assert stray["net_cash_cents"] == 10333
    assert stray["payments_cents"] == 11110
    assert stray["refunds_cents"] == 777
    assert stray["methods"] == {}
    assert stray["direction"] == "declining"
    assert stray["reasons"] == ["declining_cash"]
    if scope["name"] == "category":
        empty = entries["EMPTY"]
        assert empty["fleet_assets"] == 0
        assert empty["net_cash_cents"] == 0
        assert empty["direction"] == "insufficient_data"
        assert empty["peak_month"] is None
        assert empty["net_cash_per_rentable_asset_cents"] is None
        assert empty["reasons"] == ["no_cash_collected", "empty", "no_rentable_assets"]
        lift = entries["LIFT"]
        assert lift["fleet_assets"] == 1
        assert lift["rentable_assets"] == 0
        assert lift["reasons"] == ["no_cash_collected", "no_rentable_assets"]
    else:
        east = entries["EAST"]
        assert east["active"] is False
        assert east["fleet_assets"] == 0
        assert east["net_cash_cents"] == 0
        assert east["direction"] == "insufficient_data"
        assert east["peak_month"] is None
        assert east["net_cash_per_rentable_asset_cents"] is None
        assert east["reasons"] == ["no_cash_collected", "inactive_depot", "no_rentable_assets"]
        west = entries["WEST"]
        assert west["fleet_assets"] == 1
        assert west["rentable_assets"] == 0
        assert west["reasons"] == ["no_cash_collected", "no_rentable_assets"]


def test_fleet_months_and_reconciliation(world: Store, scope: dict[str, Any]) -> None:

    report = scope["report"](world, START, END)
    totals = report["totals"]
    assert totals[scope["count"]] == 4
    assert totals["entry_count"] == 5
    assert totals[scope["active_count"]] == 2
    assert_payment_fleet_reconciliation(
        report,
        active_field=scope["active_count"],
        active_values=[2, 2, 2, 2],
        settlement_count=10,
        declining=2,
        insufficient_data=2,
    )


def test_filters_limit_single_and_rows(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        second = scope["report"](world, START, END, category_code="TOOL")
        assert month_field(second[scope["entries"]], scope["code"]) == ["TOOL"]
    else:
        second = scope["report"](world, START, END, depot_code="SOUTH")
        assert [e[scope["code"]] for e in second[scope["entries"]]] == ["SOUTH"]
    assert second[scope["entries"]][0]["rank"] == 2  # fleet rank kept
    assert second["totals"]["net_cash_cents"] == 205001  # totals cover all
    if scope["name"] == "category":
        stray = scope["report"](world, START, END, category_code="unattributed")
        assert month_field(stray[scope["entries"]], scope["code"]) == ["unattributed"]
    else:
        stray = scope["report"](world, START, END, depot_code="unattributed")
        assert [e[scope["code"]] for e in stray[scope["entries"]]] == ["unattributed"]
    assert stray[scope["entries"]][0]["net_cash_cents"] == 10333
    if scope["name"] == "category":
        north = scope["report"](world, START, END, depot_code="NORTH")
        assert north[scope["cross_code"]] == "NORTH"
        assert north["totals"]["net_cash_cents"] == 105001
        assert north["totals"]["out_of_scope_net_cash_cents"] == 100000
        assert (
            north["totals"]["net_cash_cents"]
            + north["totals"]["unattributed_net_cash_cents"]
            + north["totals"]["out_of_scope_net_cash_cents"]
            == north["totals"]["window_net_cash_cents"]
            == 215334
        )
        south = scope["report"](world, START, END, depot_code="SOUTH")
        assert south["totals"]["net_cash_cents"] == 100000
        assert south["totals"]["out_of_scope_net_cash_cents"] == 105001

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["POWER", "TOOL"],
            limit=2,
            count_field="category_count",
            count=2,
            totals={"net_cash_cents": 205001},
        )

        assert_trend_single(
            scope["trend"],
            world,
            "POWER",
            START,
            END,
            "category",
            scope["code"],
            1,
            totals={"net_cash_cents": 205001},
        )
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "HEAVY", START, END)
    else:
        power = scope["report"](world, START, END, category_code="POWER")
        assert power[scope["cross_code"]] == "POWER"
        assert power["totals"]["net_cash_cents"] == 105001
        assert power["totals"]["out_of_scope_net_cash_cents"] == 100000
        assert (
            power["totals"]["net_cash_cents"]
            + power["totals"]["unattributed_net_cash_cents"]
            + power["totals"]["out_of_scope_net_cash_cents"]
            == power["totals"]["window_net_cash_cents"]
            == 215334
        )
        tool = scope["report"](world, START, END, category_code="TOOL")
        assert tool["totals"]["net_cash_cents"] == 100000
        assert tool["totals"]["out_of_scope_net_cash_cents"] == 105001

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["NORTH", "SOUTH"],
            limit=2,
            count_field="depot_count",
            count=2,
            totals={"net_cash_cents": 205001},
        )

        assert_trend_single(
            scope["trend"],
            world,
            "NORTH",
            START,
            END,
            "depot",
            scope["code"],
            1,
            totals={"net_cash_cents": 205001},
        )
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "NOWHERE", START, END)

    rows = scope["rows"](scope["report"](world, START, END))
    assert len(rows) == 20
    assert rows[0][scope["code"]] == scoped(scope, "POWER", "NORTH")
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cash_cents"] == 20001
    assert sum(r["net_cash_cents"] for r in rows) == 215334
    assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])


def test_partial_months_offset_and_empty(
    world: Store, scope: dict[str, Any], tmp_path: Path
) -> None:

    partial = partial_trend_report(scope["report"], world)
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    # January settlements on the 5th fall before the window; February's count.
    assert partial["totals"]["window_payments_cents"] == 57777
    assert partial["totals"]["window_net_cash_cents"] == 52777
    offset = offset_trend_report(scope["report"], world)
    assert offset["totals"]["window_net_cash_cents"] == 215334
    fresh = Store.open(tmp_path / "empty.db")
    if scope["name"] == "category":
        try:
            empty = scope["report"](fresh, START, END)
            with raises_code(NotFoundError, scope["not_found"]):
                scope["report"](fresh, START, END, category_code="unattributed")
        finally:
            fresh.close()
    else:
        try:
            empty = scope["report"](fresh, START, END)
            with raises_code(NotFoundError, scope["not_found"]):
                scope["report"](fresh, START, END, depot_code="unattributed")
        finally:
            fresh.close()
    assert empty[scope["entries"]] == []
    assert empty["totals"]["net_cash_cents"] == 0
    assert empty["totals"]["window_net_cash_cents"] == 0
    assert month_field(empty["fleet_months"], "net_cash_cents") == [0, 0, 0, 0]


def test_validation(world: Store, scope: dict[str, Any]) -> None:

    assert_trend_validation(scope["report"], world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z")
    if scope["name"] == "category":
        with raises_code(NotFoundError, scope["not_found"]):
            scope["report"](world, START, END, category_code="HEAVY")
        with raises_code(NotFoundError, scope["cross_not_found"]):
            scope["report"](world, START, END, depot_code="NOWHERE")
    else:
        with raises_code(NotFoundError, scope["not_found"]):
            scope["report"](world, START, END, depot_code="NOWHERE")
        with raises_code(NotFoundError, scope["cross_not_found"]):
            scope["report"](world, START, END, category_code="HEAVY")
