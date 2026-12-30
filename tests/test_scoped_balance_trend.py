"""Category and depot balance trend: exact balances, opening carry and reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BALANCE_TREND_MONEY_KEYS,
    assert_balance_validation_hostile,
    assert_fields,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    empty_trend_report,
    month_field,
    raises_code,
)
from kitward.category_balance_trend import (
    category_balance_trend,
    category_balance_trend_report,
    category_balance_trend_rows,
)
from kitward.depot_balance_trend import (
    depot_balance_trend,
    depot_balance_trend_report,
    depot_balance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_balance_world
from trend_seeders import (
    assert_trend_limited,
    assert_trend_offset_exact,
    assert_trend_rows_refuse_foreign,
    assert_trend_single,
    assert_trend_unknown,
    scoped,
    trend_scopes,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)

SCOPES = trend_scopes(
    (category_balance_trend_report, category_balance_trend, category_balance_trend_rows),
    (depot_balance_trend_report, depot_balance_trend, depot_balance_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


@pytest.fixture()
def world(store: Store, scope: dict[str, Any]) -> Store:
    return seed_scoped_balance_world(store, scope["name"])


def test_balances_opening_carry_and_trend_are_exact(world: Store, scope: dict[str, Any]) -> None:
    before = audit_count(world)
    report = scope["report"](world, START, END)
    assert audit_count(world) == before  # read-only
    if scope["name"] == "category":
        assert [e[scope["code"]] for e in report[scope["entries"]]] == ["POWER", "TOOL", "EMPTYCAT"]
    entries = by_code(report[scope["entries"]], scope["code"])
    first = entries["POWER"] if scope["name"] == "category" else entries["NORTH"]
    assert first["rank"] == 1
    assert first["registered_asset_count"] == 3
    if scope["name"] == "category":
        assert first["registered_depot_count"] == 1
    assert first["balance_asset_count"] == 3
    if scope["name"] == "category":
        assert first["rental_count"] == 5
        assert first["retired_asset_balance"] is True
    assert first["opening_balance_cents"] == 4000
    assert month_field(first["months"], "opening_balance_cents") == [4000, 24001, 35000, 66000]
    assert month_field(first["months"], "closing_balance_cents") == [24001, 35000, 66000, 89000]
    assert month_field(first["months"], "net_change_cents") == [20001, 10999, 31000, 23000]
    if scope["name"] == "category":
        assert month_field(first["months"], "charges_cents") == [20001, 20000, 30000, 40000]
        assert month_field(first["months"], "charge_count") == [3, 1, 1, 1]
        assert month_field(first["months"], "settlement_count") == [0, 3, 1, 2]
        assert month_field(first["months"], "settlement_rate_percent") == [0.0, 45.01, -3.33, 42.5]
    assert first["charges_cents"] == 110001
    assert first["payments_cents"] == 24001
    assert first["refunds_cents"] == 1000
    assert first["writeoffs_cents"] == 2000
    assert first["net_change_cents"] == 85000
    assert first["closing_balance_cents"] == 89000
    if scope["name"] == "category":
        assert first["settlement_rate_percent"] == 22.73
        assert first["share_of_scope_closing_balance_percent"] == 100.0
        assert first["closing_balance_per_rental_cents"] == 17800.0
        assert first["months"][3]["trailing_3m_average_closing_balance_cents"] == 63333.33
    else:
        assert first["share_of_scope_closing_balance_percent"] == 99.13
    assert first["direction"] == "growing"
    if scope["name"] == "category":
        assert first["slope_cents_per_month"] == 22599.7
    assert first["momentum_cents"] == 95999
    assert first["momentum_percent"] == 162.71
    assert first["peak_month"] == "2026-04"
    assert first["peak_closing_balance_cents"] == 89000
    if scope["name"] == "category":
        assert_fields(
            first,
            reasons=[
                "balance_growing",
                "outstanding_balance",
                "writeoffs_present",
                "balance_after_retirement",
            ],
        )

        second = entries["TOOL"]
        assert second["rank"] == 2
        assert second["registered_asset_count"] == 2
        assert second["balance_asset_count"] == 1
    else:
        assert first["reasons"] == ["balance_growing", "outstanding_balance", "writeoffs_present"]

        second = entries["SOUTH"]
    assert second["opening_balance_cents"] == 40000
    assert month_field(second["months"], "closing_balance_cents") == [30000, 20000, 10000, 0]
    assert second["charges_cents"] == 40000
    assert second["payments_cents"] == 80000
    assert second["closing_balance_cents"] == 0
    assert second["direction"] == "declining"
    assert second["slope_cents_per_month"] == -10000.0
    assert second["reasons"] == ["balance_declining", "settled_in_full"]
    if scope["name"] == "category":
        empty = entries["EMPTYCAT"]
    else:
        east = entries["EAST"]
        assert east["active"] is False
        assert east["closing_balance_cents"] == 777
        assert east["direction"] == "insufficient_data"
        assert_fields(
            east, reasons=["single_active_month", "outstanding_balance", "inactive_depot_balance"]
        )

        empty = entries["EMPTY"]
    assert empty["closing_balance_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["reasons"] == scoped(
        scope, ["no_balance_activity", scope["empty_reason"]], ["no_balance_activity"]
    )


def test_fleet_totals_and_reconciliation_are_exact(world: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "closing_balance_cents") == scoped(
        scope, [54001, 55000, 76000, 89000], [54778, 55777, 76777, 89777]
    )
    assert month_field(fleet, "unattributed_net_change_cents") == [7777, -777, -555, 0]
    if scope["name"] == "category":
        assert month_field(fleet, scope["active_count"]) == [2, 2, 2, 2]
    totals = report["totals"]
    if scope["name"] == "category":
        assert totals[scope["count"]] == 3 and totals[scope["active_count"]] == 2
        assert totals[scope["top"]] == "POWER"
    assert totals["opening_balance_cents"] == 44000
    assert totals["closing_balance_cents"] == scoped(scope, 89000, 89777)
    assert totals["charges_cents"] == scoped(scope, 150001, 150778)
    assert totals["payments_cents"] == 104001
    assert totals["refunds_cents"] == 1000
    assert totals["writeoffs_cents"] == 2000
    if scope["name"] == "category":
        assert totals["net_change_cents"] == 45000
        assert totals["event_count"] == 20  # line incidences
    else:
        assert totals["net_change_cents"] == 45777
    assert totals["unattributed_charges_cents"] == 7777
    assert totals["unattributed_payments_cents"] == 1332
    assert totals["unattributed_closing_balance_cents"] == 6445
    assert totals["window_charges_cents"] == scoped(scope, 157778, 158555)
    assert totals["window_payments_cents"] == 105333
    assert totals["window_net_change_cents"] == scoped(scope, 51445, 52222)
    assert totals["window_opening_balance_cents"] == 44000
    if scope["name"] == "category":
        assert totals["window_closing_balance_cents"] == 95445
        # Custody in the window is beside the balance, never netted into it.
        assert totals["window_excluded_deposit_cents"] == 9999
    else:
        assert totals["window_closing_balance_cents"] == 96222
        assert totals["window_excluded_deposit_cents"] == 9999
    assert totals["window_excluded_deposit_refund_cents"] == 8888
    assert totals["window_excluded_custody_count"] == 2
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=BALANCE_TREND_MONEY_KEYS
    )
    assert totals["direction_counts"] == scoped(
        scope,
        {"growing": 1, "stable": 0, "declining": 1, "insufficient_data": 1},
        {"growing": 1, "stable": 0, "declining": 1, "insufficient_data": 2},
    )


def test_filters_limit_single_and_rows(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        north = scope["report"](world, START, END, depot_code="NORTH")
        entries = by_code(north[scope["entries"]], scope["code"])
        assert entries["POWER"]["closing_balance_cents"] == 89000  # its lines are homed NORTH
        assert entries["TOOL"]["event_count"] == 0  # SOUTH lines out of scope
        assert entries["TOOL"]["opening_balance_cents"] == 0
        totals = north["totals"]
    else:
        power = scope["report"](world, START, END, category_code="POWER")
        totals = power["totals"]
    assert totals["opening_balance_cents"] == 4000
    assert totals["closing_balance_cents"] == 89000
    assert totals["charges_cents"] == 110001
    assert totals["out_of_scope_charges_cents"] == scoped(scope, 40000, 40777)
    assert totals["out_of_scope_payments_cents"] == 80000
    assert totals["out_of_scope_opening_balance_cents"] == 40000
    assert totals["out_of_scope_closing_balance_cents"] == scoped(scope, 0, 777)
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=BALANCE_TREND_MONEY_KEYS[:3]
    )
    if scope["name"] == "category":
        only = scope["report"](world, START, END, category_code="TOOL")
        assert [e[scope["code"]] for e in only[scope["entries"]]] == ["TOOL"]
        assert only[scope["entries"]][0]["rank"] == 2  # fleet rank kept
        assert only["totals"]["closing_balance_cents"] == 89000  # totals cover the fleet

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["POWER"],
            limit=1,
            totals={"closing_balance_cents": 89000},
        )

        assert_trend_single(
            scope["trend"],
            world,
            "TOOL",
            START,
            END,
            "category",
            scope["code"],
            2,
            totals={"top_category": "POWER"},
        )
        assert_trend_unknown(
            world,
            START,
            END,
            "NOWHERE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=("category", "depot"),
        )
    else:
        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["NORTH", "EAST"],
            limit=2,
            totals={"closing_balance_cents": 89777},
        )

        single = scope["trend"](world, "SOUTH", START, END)
        assert single["depot"]["rank"] == 3
        assert single["depot"]["closing_balance_cents"] == 0
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "NOWHERE", START, END)

    rows = scope["rows"](scope["report"](world, START, END))
    if scope["name"] == "category":
        assert len(rows) == 12
        assert sum(int(r["net_change_cents"]) for r in rows) == 45000
        assert rows[0][scope["code"]] == "POWER" and rows[0]["rank"] == 1
        assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])
    else:
        assert len(rows) == 16
        assert sum(int(r["net_change_cents"]) for r in rows) == 45777
        with raises_code(ValidationError, "bad_report"):
            scope["rows"](
                {scope["entries"]: [{scope["code"]: "X", "months": [{"month": "2026-01"}]}]}
            )


def test_partial_months_offsets_and_empty_store(
    world: Store, scope: dict[str, Any], tmp_path: Path
) -> None:
    partial = scope["report"](world, "2026-01-15T00:00:00Z", END)
    assert partial["fleet_months"][0]["complete"] is False
    if scope["name"] == "category":
        # Everything before 15 January folds into the opening balance.
        assert partial["totals"]["opening_balance_cents"] == 54001
        assert partial["totals"]["closing_balance_cents"] == 89000
    else:
        assert partial["totals"]["opening_balance_cents"] == 54778
        assert partial["totals"]["closing_balance_cents"] == 89777
    assert partial["totals"]["unattributed_opening_balance_cents"] == 7777
    if scope["name"] == "category":
        assert_trend_offset_exact(
            scope["report"],
            world,
            START,
            END,
            "2026-01-01T05:30:00+05:30",
            "2026-05-01T05:30:00+05:30",
            "2026-01-01T00:00:00Z",
        )

        empty = empty_trend_report(tmp_path, scope["report"], START, END)
        assert empty[scope["entries"]] == [] and empty[scope["count"]] == 0
        assert empty["totals"][scope["top"]] is None
        assert empty["totals"]["closing_balance_cents"] == 0
        assert month_field(empty["fleet_months"], "closing_balance_cents") == [0, 0, 0, 0]
    else:
        offset = scope["report"](world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30")
        plain = scope["report"](world, START, END)
        assert offset["totals"] == plain["totals"]
        assert offset["starts_at"] == plain["starts_at"]


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_validation(world: Store, scope: dict[str, Any]) -> None:
    assert_trend_validation(
        scope["report"], world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z", broken_tz=True
    )
    with raises_code(ValidationError, "bad_time"):
        scope["report"](
            world, START, datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-14)))
        )
    with raises_code(ValidationError, "blank"):
        scope["report"](world, START, END, category_code="  ")


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    empty = scope["report"](store, START, END)
    assert empty[scope["entries"]] == []
    assert empty["totals"]["closing_balance_cents"] == 0
    assert month_field(empty["fleet_months"], "closing_balance_cents") == [0, 0, 0, 0]


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_validation_and_hostile_inputs(world: Store, scope: dict[str, Any]) -> None:
    assert_balance_validation_hostile(
        scope["report"], world, START, END, (scope["name"], scope["other"])
    )
