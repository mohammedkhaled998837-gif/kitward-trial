"""Category and depot damage trend over calendar months, exact.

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
    insert_asset,
    insert_categories,
    insert_charge,
    insert_customer,
    insert_depots,
    insert_returned_rental,
    month_field,
)
from kitward.category_damage_trend import (
    category_damage_trend,
    category_damage_trend_report,
    category_damage_trend_rows,
)
from kitward.depot_damage_trend import (
    depot_damage_trend,
    depot_damage_trend_report,
    depot_damage_trend_rows,
)
from kitward.store import Store
from scoped_trend_seeders import assert_worsening_rate_entry, seed_scoped_damage_world
from trend_seeders import assert_scoped_rate_filter_limit_single_rows, scoped, trend_scopes

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
POWER_DAMAGED = (0, 0, 1, 1, 2, 2)
TOOL_DAMAGED = (2, 2, 1, 1, 0, 0)
NORTH_DAMAGED = (0, 0, 1, 1, 2, 2)
SOUTH_DAMAGED = (2, 2, 1, 1, 0, 0)

SCOPES = trend_scopes(
    (category_damage_trend_report, category_damage_trend, category_damage_trend_rows),
    (depot_damage_trend_report, depot_damage_trend, depot_damage_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def seed_world(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_damage_world(store, scope["name"])


def test_worsening_and_improving_scoped_exact(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    before = audit_count(store)
    report = scope["report"](store, START, END)
    assert audit_count(store) == before
    assert report["severe_net_cents"] == 50000
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        first, second, empty = entries["POWER"], entries["TOOL"], entries["EMPTY"]

        assert first["assets"] == 2 and first["rentable_assets"] == 2
        assert_month_fields(
            first["months"], damage_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
        )
        assert first["returns"] == 12 and first["lines"] == 12 and first["damaged"] == 6
        assert first["clean"] == 6 and first["damage_rate_percent"] == 50.0
    else:
        first, second = entries["NORTH"], entries["SOUTH"]
        east, west = entries["EAST"], entries["WEST"]

        assert_month_fields(
            first["months"], damage_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
        )
        assert month_field(first["months"], "net_cents") == [0, 0, 54000, 60000, 120000, 120000]
        assert first["returns"] == 12 and first["damaged"] == 6 and first["clean"] == 6
        assert first["damage_rate_percent"] == 50.0
    assert_worsening_rate_entry(first)
    assert first["longest_damage_streak"] == 4 and first["longest_clean_streak"] == 2
    if scope["name"] == "category":
        assert first["charges"] == 7
        assert first["gross_cents"] == 360000 and first["credits_cents"] == -6000
        assert first["net_cents"] == 354000
    else:
        assert first["charges"] == 7 and first["gross_cents"] == 360000
        assert first["credits_cents"] == -6000 and first["net_cents"] == 354000
    assert first["average_net_per_damaged_cents"] == 59000
    assert first["average_net_per_return_cents"] == 29500
    assert first["max_net_cents"] == 60000 and first["severe"] == 6
    assert first["share_of_damaged_percent"] == 50.0
    if scope["name"] == "category":
        assert first["share_of_net_percent"] == 74.68
        assert first["rank"] == 1
    else:
        assert first["share_of_net_percent"] == 74.68 and first["rank"] == 1
        assert first["fleet_assets"] == 2 and first["rentable_assets"] == 2
        assert first["assets"] == 1 and first["lines"] == 12 and first["customers"] == 1
    assert first["open_damaged"] == 1 and first["open_net_cents"] == 70000
    assert_fields(
        first,
        reasons=[
            "rate_worsening",
            "high_damage_rate",
            "severe_damage",
            "credits_present",
            "open_damage",
        ],
    )
    if scope["name"] == "category":
        assert second["assets"] == 1 and second["slope_points_per_month"] == -22.86
    else:
        assert second["slope_points_per_month"] == -22.86
    assert second["direction"] == "strong_improvement"
    assert second["half_rate_change_points"] == -66.67
    if scope["name"] == "category":
        assert second["charges"] == 6
        assert second["gross_cents"] == 120000 and second["credits_cents"] == 0
        assert second["net_cents"] == 120000 and second["severe"] == 0
        assert second["share_of_net_percent"] == 25.32
        assert second["open_damaged"] == 0
    else:
        assert second["charges"] == 6 and second["gross_cents"] == 120000
        assert second["credits_cents"] == 0 and second["net_cents"] == 120000
        assert second["average_net_per_damaged_cents"] == 20000
        assert second["share_of_net_percent"] == 25.32 and second["severe"] == 0
        assert second["open_damaged"] == 0 and second["rank"] == 2
    assert second["reasons"] == ["rate_improving", "high_damage_rate"]
    if scope["name"] == "category":
        assert empty["assets"] == 0 and empty["rentable_assets"] == 0
        assert empty["direction"] == "no_returns"
        assert empty["reasons"] == ["no_returns", "empty"]
        assert empty["damage_rate_percent"] is None
        assert empty["average_net_per_damaged_cents"] is None
        assert empty["months"][0]["damage_rate_percent"] is None
        assert empty["rank"] == 3
    else:
        assert east["active"] is False and east["direction"] == "no_returns"
        assert east["reasons"] == ["inactive_depot", "no_returns", "no_rentable_assets"]
        assert east["damage_rate_percent"] is None
        assert east["average_net_per_damaged_cents"] is None
        assert east["months"][0]["damage_rate_percent"] is None
        assert west["fleet_assets"] == 1 and west["rentable_assets"] == 0
        assert west["reasons"] == ["no_returns", "no_rentable_assets"]

    totals = report["totals"]
    if scope["name"] == "category":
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
    else:
        assert totals["returns"] == 24 and totals["damaged"] == 12 and totals["clean"] == 12
        assert totals["damage_rate_percent"] == 50.0
        assert totals["charges"] == 13 and totals["gross_cents"] == 480000
        assert totals["credits_cents"] == -6000 and totals["net_cents"] == 474000
        assert totals["severe"] == 6
        assert totals["open_damaged"] == 1 and totals["open_net_cents"] == 70000
        assert totals[scope["entries"]] == 4 and totals["active_depots"] == 3
        assert totals["depots_with_damage"] == 2 and totals["unattributed_returns"] == 0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    if scope["name"] == "category":
        assert totals["fastest_worsening_category"] == "POWER"
        assert totals["highest_rate_category"] == "POWER"
        assert totals[scope["entries"]] == 3 and totals["categories_with_damage"] == 2
    else:
        assert totals["fastest_worsening_depot"] == "NORTH"
        assert totals["highest_rate_depot"] == "NORTH"
    assert_count_values(
        totals,
        "direction_counts",
        strong_worsening=1,
        strong_improvement=1,
        no_returns=scoped(scope, 1, 2),
    )
    assert month_field(report["months"], "damage_rate_percent") == [50.0] * 6
    if scope["name"] == "depot":
        assert_month_fields(
            report["months"], net_cents=[40000, 40000, 74000, 80000, 120000, 120000]
        )
    assert all(month_field(report["months"], "complete"))


def test_scoped_filter_limit_single_and_rows(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    assert_scoped_rate_filter_limit_single_rows(
        store,
        scope,
        START,
        END,
        count_field="returns",
        bad_field="damaged",
        no_direction="no_returns",
        reasons=True,
        money_field="net_cents",
        money_total=474000,
        branch_totals={
            "category": {"open_damaged": 1},
            "depot": {"net_cents": 354000, "open_damaged": 1},
        },
    )


def test_cross_scoped_split_and_unattributed(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        north, south = insert_depots(store, "NORTH", "SOUTH")
        first, second = insert_categories(store, "POWER", "TOOL")
    else:
        first, second = insert_depots(store, "NORTH", "SOUTH")
        power, tool = insert_categories(store, "POWER", "TOOL")
    customer = insert_customer(store, "CUST-1")
    if scope["name"] == "category":
        # AAA is POWER at SOUTH, BBB is TOOL at NORTH: the odd cents of
        # the house split land on the first line by depot, BBB.
        aaa = insert_asset(store, "AAA-1", south, first)
        bbb = insert_asset(store, "BBB-1", north, second)
        insert_returned_rental(
            store,
            1,
            customer,
            [aaa, bbb],
            checked_out_at="2026-02-08T00:00:00Z",
            due_at="2026-02-10T00:00:00Z",
            deposit_held_cents=100000,
        )
    else:
        gen = insert_asset(store, "GEN-1", first, power)
        saw = insert_asset(store, "SAW-1", second, tool)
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
    if scope["name"] == "category":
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
    else:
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
    report = scope["report"](
        store, START, scoped(scope, "2026-04-01T00:00:00Z", "2026-05-01T00:00:00Z")
    )
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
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
    else:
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
        assert report["totals"][scope["entries"]] == 2
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None
    if scope["name"] == "category":
        assert report["months"][1]["unattributed_returns"] == 1


def test_partial_months_and_offset_equivalence(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    # February and early-March returns: first damaged 0+1, second 2+1, of eight.
    assert_partial_offset_totals(scope["report"], store, START, END, returns=8, damaged=4)


def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    assert_empty_trend(
        scope["report"],
        store,
        START,
        END,
        scope["entries"],
        returns=0,
        damage_rate_percent=None,
        **{f"fastest_worsening_{scope['name']}": None, f"highest_rate_{scope['name']}": None},
    )


def test_validation(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "depot":
        seed_world(store, scope)
    assert_trend_validation(
        scope["report"], store, START, END, filters={scope["cross_code"]: "NOPE"}
    )
