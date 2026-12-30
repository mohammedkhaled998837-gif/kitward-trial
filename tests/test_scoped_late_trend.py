"""Category and depot late trend over calendar months, exact.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import (
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_partial_offset_totals,
    assert_trend_validation,
    audit_count,
    by_code,
    hire_returned_at,
    insert_asset,
    insert_categories,
    insert_charge,
    insert_customer,
    insert_depots,
    month_field,
    raises_code,
)
from kitward.category_late_trend import (
    category_late_trend,
    category_late_trend_report,
    category_late_trend_rows,
)
from kitward.depot_late_trend import (
    depot_late_trend,
    depot_late_trend_report,
    depot_late_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store
from scoped_trend_seeders import assert_worsening_rate_entry, seed_scoped_late_world
from trend_seeders import assert_scoped_rate_filter_limit_single_rows, scoped, trend_scopes

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
NORTH_LATE = (0, 0, 1, 1, 2, 2)
SOUTH_LATE = (2, 2, 1, 1, 0, 0)

SCOPES = trend_scopes(
    (category_late_trend_report, category_late_trend, category_late_trend_rows),
    (depot_late_trend_report, depot_late_trend, depot_late_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def seed_world(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_late_world(store, scope["name"])


def test_worsening_and_improving_scoped_exact(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    before = audit_count(store)
    report = scope["report"](store, START, END)
    assert audit_count(store) == before
    assert report["grace_seconds"] == 7200
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        first, second, empty = entries["POWER"], entries["TOOL"], entries["EMPTY"]

        assert first["assets"] == 2 and first["rentable_assets"] == 2
        assert_month_fields(first["months"], late_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0])
        assert first["returns"] == 12 and first["lines"] == 12 and first["late"] == 6
        assert first["on_time"] == 6 and first["within_grace"] == 0 and first["early"] == 0
    else:
        first, second = entries["NORTH"], entries["SOUTH"]
        east, west = entries["EAST"], entries["WEST"]

        assert_month_fields(first["months"], late_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0])
        assert first["returns"] == 12 and first["late"] == 6 and first["on_time"] == 6
        assert first["within_grace"] == 0 and first["early"] == 0
    assert first["late_rate_percent"] == 50.0
    assert_worsening_rate_entry(first)
    assert first["longest_late_streak"] == 4 and first["longest_clean_streak"] == 2
    assert first["late_days"] == 12 and first["average_late_days"] == 2.0
    assert first["max_late_days"] == 2 and first["late_seconds"] == 6 * 50 * 3600
    assert first["expected_cents"] == 120000 and first["charged_cents"] == 90000
    assert first["variance_cents"] == -30000
    assert first["share_of_late_percent"] == 50.0 and first["rank"] == 1
    if scope["name"] == "depot":
        assert first["fleet_assets"] == 2 and first["rentable_assets"] == 2
        assert first["assets"] == 1 and first["lines"] == 12 and first["customers"] == 1
    assert first["still_out_overdue"] == 1 and first["still_out_billable"] == 1
    assert first["still_out_max_days"] == 11
    assert_fields(
        first, reasons=["rate_worsening", "high_late_rate", "fees_waived", "still_out_overdue"]
    )
    if scope["name"] == "category":
        assert second["assets"] == 1 and second["slope_points_per_month"] == -22.86
    else:
        assert second["slope_points_per_month"] == -22.86
    assert second["direction"] == "strong_improvement"
    assert second["half_rate_change_points"] == -66.67
    assert second["expected_cents"] == 120000 and second["charged_cents"] == 120000
    assert second["variance_cents"] == 0 and second["still_out_overdue"] == 0
    if scope["name"] == "depot":
        assert second["rank"] == 2
    assert second["reasons"] == ["rate_improving", "high_late_rate"]
    if scope["name"] == "category":
        assert empty["assets"] == 0 and empty["rentable_assets"] == 0
        assert empty["direction"] == "no_returns"
        assert empty["reasons"] == ["no_returns", "empty"]
        assert empty["late_rate_percent"] is None and empty["average_late_days"] is None
        assert empty["months"][0]["late_rate_percent"] is None
        assert empty["rank"] == 3
    else:
        assert east["active"] is False and east["direction"] == "no_returns"
        assert east["reasons"] == ["inactive_depot", "no_returns", "no_rentable_assets"]
        assert east["late_rate_percent"] is None and east["average_late_days"] is None
        assert east["months"][0]["late_rate_percent"] is None
        assert west["fleet_assets"] == 1 and west["rentable_assets"] == 0
        assert west["reasons"] == ["no_returns", "no_rentable_assets"]

    totals = report["totals"]
    if scope["name"] == "category":
        assert totals["returns"] == 24 and totals["attributed_returns"] == 24
        assert totals["unattributed_returns"] == 0 and totals["lines"] == 24
        assert totals["late"] == 12 and totals["attributed_late"] == 12
    else:
        assert totals["returns"] == 24 and totals["late"] == 12
    assert totals["late_rate_percent"] == 50.0
    assert totals["late_days"] == 24 and totals["expected_cents"] == 240000
    if scope["name"] == "category":
        assert totals["charged_cents"] == 210000 and totals["charged_share_cents"] == 210000
        assert totals["variance_cents"] == -30000
    else:
        assert totals["charged_cents"] == 210000 and totals["variance_cents"] == -30000
    assert totals["still_out_overdue"] == 1 and totals["still_out_billable"] == 1
    if scope["name"] == "depot":
        assert totals[scope["entries"]] == 4 and totals["active_depots"] == 3
        assert totals["depots_with_late"] == 2 and totals["unattributed_returns"] == 0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    if scope["name"] == "category":
        assert totals["fastest_worsening_category"] == "POWER"
        assert totals["highest_rate_category"] == "POWER"
        assert totals[scope["entries"]] == 3 and totals["categories_with_late"] == 2
    else:
        assert totals["fastest_worsening_depot"] == "NORTH"
        assert totals["highest_rate_depot"] == "NORTH"
    assert_count_values(totals, "direction_counts", strong_worsening=1, strong_improvement=1)
    if scope["name"] == "category":
        assert totals["direction_counts"]["no_returns"] == 1
        assert month_field(report["months"], "late_rate_percent") == [50.0] * 6
        assert all(month_field(report["months"], "complete"))
    else:
        assert totals["direction_counts"]["no_returns"] == 2
        assert [m["late_rate_percent"] for m in report["months"]] == [50.0] * 6
        assert all(m["complete"] for m in report["months"])


def test_scoped_filter_limit_single_and_rows(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    assert_scoped_rate_filter_limit_single_rows(
        store,
        scope,
        START,
        END,
        count_field="returns",
        bad_field="late",
        no_direction="no_returns",
        reasons=True,
        money_field="charged_cents",
        money_total=210000,
        branch_totals={"category": {"still_out_overdue": 1}, "depot": {"still_out_overdue": 1}},
    )


def test_cross_scoped_split_unattributed_grace_and_early(
    store: Store, scope: dict[str, Any]
) -> None:
    if scope["name"] == "category":
        north, south = insert_depots(store, "NORTH", "SOUTH")
        first, second = insert_categories(store, "POWER", "TOOL")
    else:
        first, second = insert_depots(store, "NORTH", "SOUTH")
        power, tool = insert_categories(store, "POWER", "TOOL")
    customer = insert_customer(store, "CUST-1")
    if scope["name"] == "category":
        # AAA is POWER at SOUTH, BBB is TOOL at NORTH: the odd cent of
        # the house split lands on the first line by depot, BBB.
        aaa = insert_asset(store, "AAA-1", south, first)
        bbb = insert_asset(store, "BBB-1", north, second)
        # Shared hire due 10 Feb, back 11 Feb 03:00: 27 hours over, two billable days.
        hire_returned_at(
            store,
            1,
            customer,
            [aaa, bbb],
            checked_out_at="2026-02-08T00:00:00Z",
            due_at="2026-02-10T00:00:00Z",
            returned_at="2026-02-11T03:00:00Z",
            late_charge_cents=10001,
        )
        # AAA back an hour after due in March: within grace, not late.
        hire_returned_at(
            store,
            2,
            customer,
            [aaa],
            checked_out_at="2026-03-08T00:00:00Z",
            due_at="2026-03-10T00:00:00Z",
            returned_at="2026-03-10T01:00:00Z",
        )
        # BBB back a day early in March.
        hire_returned_at(
            store,
            3,
            customer,
            [bbb],
            checked_out_at="2026-03-08T00:00:00Z",
            due_at="2026-03-10T00:00:00Z",
            returned_at="2026-03-09T00:00:00Z",
        )
        # A line-less returned rental, late, with its own late charge.
        store.connection.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (4, ?, '2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', "
            "'fulfilled', '2026-02-01T00:00:00Z')",
            (customer,),
        )
        store.connection.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (4, 4, "
            "'2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', '2026-02-12T00:00:00Z', "
            "'returned', 0, '2026-02-08T00:00:00Z')"
        )
        insert_charge(store, 4, "late", 777, "2026-02-12T00:00:00Z")
    else:
        gen = insert_asset(store, "GEN-1", first, power)
        saw = insert_asset(store, "SAW-1", second, tool)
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
    report = scope["report"](
        store, START, scoped(scope, "2026-04-01T00:00:00Z", "2026-05-01T00:00:00Z")
    )
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        power_entry, tool_entry = entries["POWER"], entries["TOOL"]
        assert power_entry["returns"] == 2 and power_entry["lines"] == 2
        assert power_entry["late"] == 1 and power_entry["within_grace"] == 1
        assert power_entry["late_days"] == 2
        assert power_entry["late_seconds"] == 27 * 3600 + 3600
        assert power_entry["expected_cents"] == 20000
        assert power_entry["charged_cents"] == 5000
        assert power_entry["variance_cents"] == -15000
        assert power_entry["direction"] == "insufficient_data"
        assert tool_entry["returns"] == 2 and tool_entry["late"] == 1
        assert tool_entry["early"] == 1 and tool_entry["on_time"] == 1
        assert tool_entry["expected_cents"] == 20000
        assert tool_entry["charged_cents"] == 5001
        assert tool_entry["variance_cents"] == -14999

        totals = report["totals"]
        # The shared hire is one fleet return, one per category.
        assert totals["returns"] == 4 and totals["attributed_returns"] == 4
        assert totals["late"] == 2 and totals["attributed_late"] == 2
        assert totals["unattributed_returns"] == 1 and totals["unattributed_late"] == 1
        assert totals["unattributed_charged_cents"] == 777
        assert totals["charged_cents"] == 10778
        assert totals["charged_share_cents"] == 10001
        assert totals["charged_share_cents"] + totals["unattributed_charged_cents"] == 10778
        assert totals["expected_cents"] == 40000 and totals["late_days"] == 4
    else:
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
        assert report["totals"][scope["entries"]] == 2
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["late_rate_percent"] is None
    if scope["name"] == "category":
        assert report["months"][1]["unattributed_returns"] == 1


def test_partial_months_and_offset_equivalence(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    # February and early-March returns: first late 0+1, second late 2+1, of eight.
    assert_partial_offset_totals(scope["report"], store, START, END, returns=8, late=4)


def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    assert_empty_trend(
        scope["report"],
        store,
        START,
        END,
        scope["entries"],
        returns=0,
        late_rate_percent=None,
        **{f"fastest_worsening_{scope['name']}": None, f"highest_rate_{scope['name']}": None},
    )


def test_validation(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        seed_world(store, scope)
    assert_trend_validation(
        scope["report"],
        store,
        START,
        END,
        filters={scope["cross_code"]: "NOPE"} if scope["name"] == "category" else None,
    )


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_validation_scoped_filter(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    with raises_code(NotFoundError, scope["cross_not_found"]):
        scope["report"](store, START, END, category_code="NOPE")
