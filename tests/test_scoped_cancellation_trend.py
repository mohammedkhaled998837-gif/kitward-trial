"""Category and depot cancellation trend over calendar months, exact.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import (
    assert_count_values,
    assert_empty_trend,
    assert_month_fields,
    assert_partial_offset_totals,
    assert_trend_validation,
    audit_count,
    by_code,
    insert_asset,
    insert_categories,
    insert_category,
    insert_customer,
    insert_depots,
    insert_reservation,
    month_field,
)
from kitward.category_cancellation_trend import (
    category_cancellation_trend,
    category_cancellation_trend_report,
    category_cancellation_trend_rows,
)
from kitward.depot_cancellation_trend import (
    depot_cancellation_trend,
    depot_cancellation_trend_report,
    depot_cancellation_trend_rows,
)
from kitward.store import Store
from scoped_trend_seeders import assert_worsening_rate_entry, seed_scoped_cancellation_world
from trend_seeders import assert_scoped_rate_filter_limit_single_rows, scoped, trend_scopes

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
POWER_LOST = (0, 0, 1, 1, 2, 2)
TOOL_LOST = (2, 2, 1, 1, 0, 0)
NORTH_LOST = (0, 0, 1, 1, 2, 2)
SOUTH_LOST = (2, 2, 1, 1, 0, 0)

SCOPES = trend_scopes(
    (
        category_cancellation_trend_report,
        category_cancellation_trend,
        category_cancellation_trend_rows,
    ),
    (depot_cancellation_trend_report, depot_cancellation_trend, depot_cancellation_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def seed_world(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_cancellation_world(store, scope["name"])


def test_worsening_and_improving_scoped_exact(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    before = audit_count(store)
    report = scope["report"](store, START, END)
    assert audit_count(store) == before
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        first, second, empty = entries["POWER"], entries["TOOL"], entries["EMPTY"]
    else:
        first, second = entries["NORTH"], entries["SOUTH"]
        east, west = entries["EAST"], entries["WEST"]

    assert_month_fields(
        first["months"], cancellation_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
    )
    if scope["name"] == "category":
        assert first["assets"] == 2 and first["lines"] == 12
    assert first["bookings"] == 12 and first["lost"] == 6 and first["cancelled"] == 6
    assert first["cancellation_rate_percent"] == 50.0
    assert_worsening_rate_entry(first)
    assert first["longest_cancellation_streak"] == 4
    assert first["longest_quiet_streak"] == 2
    assert first["released_days"] == 12.0 and first["quoted_lost_cents"] == 120000
    assert first["notice_known"] == 6 and first["short_notice"] == 6
    assert first["unknown_notice"] == 0 and first["average_notice_days"] == 1.0
    assert first["share_of_lost_percent"] == 50.0 and first["rank"] == 1
    if scope["name"] == "depot":
        assert first["fleet_assets"] == 2 and first["rentable_assets"] == 2
        assert first["customers"] == 1 and first["assets"] == 1 and first["lines"] == 12
    assert first["reasons"] == ["rate_worsening", "high_cancellation", "short_notice"]

    assert second["slope_points_per_month"] == -22.86
    assert second["direction"] == "strong_improvement"
    assert second["half_rate_change_points"] == -66.67
    assert second["unknown_notice"] == 6 and second["average_notice_days"] is None
    if scope["name"] == "depot":
        assert second["rank"] == 2
    assert second["reasons"] == ["rate_improving", "high_cancellation", "unknown_notice"]
    if scope["name"] == "category":
        assert empty["direction"] == "no_bookings" and empty["reasons"] == ["no_bookings"]
        assert empty["assets"] == 0 and empty["cancellation_rate_percent"] is None
        assert empty["months"][0]["cancellation_rate_percent"] is None
    else:
        assert east["active"] is False and east["direction"] == "no_bookings"
        assert east["reasons"] == ["inactive_depot", "no_bookings", "no_rentable_assets"]
        assert east["cancellation_rate_percent"] is None
        assert east["months"][0]["cancellation_rate_percent"] is None
        assert west["direction"] == "no_bookings" and west["reasons"] == ["no_bookings"]
        assert west["rentable_assets"] == 1

    totals = report["totals"]
    if scope["name"] == "category":
        assert totals["bookings"] == 24 and totals["attributed_bookings"] == 24
        assert totals["unattributed_bookings"] == 0 and totals["lost"] == 12
    else:
        assert totals["bookings"] == 24 and totals["lost"] == 12
        assert totals["cancelled"] == 12 and totals["expired"] == 0
    assert totals["cancellation_rate_percent"] == 50.0
    if scope["name"] == "depot":
        assert totals["released_seconds"] == 12 * 2 * 86400
    assert totals["quoted_lost_cents"] == 240000
    if scope["name"] == "category":
        assert totals["quoted_lost_share_cents"] == 240000
    else:
        assert totals[scope["entries"]] == 4 and totals["active_depots"] == 3
        assert totals["depots_with_cancellations"] == 2
        assert totals["unattributed_bookings"] == 0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    if scope["name"] == "category":
        assert totals["fastest_worsening_category"] == "POWER"
        assert totals["highest_rate_category"] == "POWER"
        assert totals[scope["entries"]] == 3 and totals["categories_with_cancellations"] == 2
    else:
        assert totals["fastest_worsening_depot"] == "NORTH"
        assert totals["highest_rate_depot"] == "NORTH"
    assert_count_values(
        totals,
        "direction_counts",
        strong_worsening=1,
        strong_improvement=1,
        no_bookings=scoped(scope, 1, 2),
    )
    assert month_field(report["months"], "cancellation_rate_percent") == [50.0] * 6
    if scope["name"] == "depot":
        assert month_field(report["months"], "bookings") == [4] * 6
    assert all(month_field(report["months"], "complete"))


def test_scoped_filter_limit_single_and_rows(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    rows = assert_scoped_rate_filter_limit_single_rows(
        store,
        scope,
        START,
        END,
        count_field="bookings",
        bad_field="lost",
        no_direction="no_bookings",
        empty_count=True,
    )
    if scope["name"] != "category":
        power = scope["report"](store, START, END, category_code="POWER")
        assert power[scope["cross_code"]] == "POWER"
        tool = scope["report"](store, START, END, category_code="TOOL")
        assert by_code(tool[scope["entries"]], scope["code"])["SOUTH"]["bookings"] == 12
        assert by_code(tool[scope["entries"]], scope["code"])["NORTH"]["bookings"] == 0
        assert sum(int(row["bookings"]) for row in rows) == 24
        assert rows[0]["lines"] == 2 and rows[0]["assets"] == 1


def test_cross_scoped_split_and_unattributed(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        north, south = insert_depots(store, "NORTH", "SOUTH")
        first, second = insert_categories(store, "POWER", "TOOL")
    else:
        first, second = insert_depots(store, "NORTH", "SOUTH")
        category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    if scope["name"] == "category":
        gen = insert_asset(store, "GEN-1", north, first)
        saw = insert_asset(store, "SAW-1", south, second)
        shared = insert_reservation(
            store,
            customer,
            [(saw, 10000), (gen, 10000)],
            starts_at="2026-02-10T00:00:00Z",
            ends_at="2026-02-13T00:00:00Z",
            status="expired",
            quoted_cents=10001,
        )
        lineless = insert_reservation(
            store,
            customer,
            [],
            starts_at="2026-02-10T00:00:00Z",
            ends_at="2026-02-12T00:00:00Z",
            status="cancelled",
            quoted_cents=777,
        )
        for reservation in (shared, lineless):
            store.connection.execute(
                "UPDATE reservations SET created_at = '2026-01-05T00:00:00Z' WHERE id = ?",
                (reservation,),
            )
    else:
        first = insert_asset(store, "AAA-1", first, category)
        second = insert_asset(store, "BBB-1", second, category)
        # First line by depot code is NORTH, so the whole booking lands
        # there once, at full quoted value, however the lines were given.
        reservation = insert_reservation(
            store,
            customer,
            [(second, 10000), (first, 10000)],
            starts_at="2026-02-10T00:00:00Z",
            ends_at="2026-02-13T00:00:00Z",
            status="expired",
            quoted_cents=10001,
        )
        line_less = insert_reservation(
            store,
            customer,
            [],
            starts_at="2026-02-10T00:00:00Z",
            ends_at="2026-02-12T00:00:00Z",
            status="cancelled",
            quoted_cents=777,
        )
        for reservation_id in (reservation, line_less):
            store.connection.execute(
                "UPDATE reservations SET created_at = '2026-01-05T00:00:00Z' WHERE id = ?",
                (reservation_id,),
            )
        store.connection.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('op', 'reservation.cancelled', 'reservation', ?, '', "
            "'2026-02-09T00:00:00Z')",
            (line_less,),
        )
    store.connection.commit()
    report = scope["report"](store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        # Remainder on the first line by depot then asset code: NORTH first.
        assert entries["POWER"]["quoted_lost_cents"] == 5001
        assert entries["TOOL"]["quoted_lost_cents"] == 5000
        assert entries["POWER"]["expired"] == 1 and entries["POWER"]["lost"] == 1
        assert entries["POWER"]["released_days"] == 3.0
        assert entries["POWER"]["direction"] == "insufficient_data"
        assert entries["POWER"]["unknown_notice"] == 0
    else:
        assert entries["NORTH"]["bookings"] == 1 and entries["NORTH"]["lost"] == 1
        assert entries["NORTH"]["expired"] == 1
        assert entries["NORTH"]["quoted_lost_cents"] == 10001
        assert entries["NORTH"]["released_days"] == 3.0
        assert entries["NORTH"]["lines"] == 2 and entries["NORTH"]["assets"] == 2
        assert entries["NORTH"]["direction"] == "insufficient_data"
        assert entries["NORTH"]["unknown_notice"] == 0
        assert entries["SOUTH"]["bookings"] == 0
        assert entries["SOUTH"]["direction"] == "no_bookings"
        unattributed = entries["unattributed"]
        assert unattributed["bookings"] == 1 and unattributed["cancelled"] == 1
        assert unattributed["quoted_lost_cents"] == 777
        assert unattributed["released_days"] == 2.0
        assert unattributed["notice_known"] == 1 and unattributed["short_notice"] == 1
        assert unattributed["average_notice_days"] == 1.0
    totals = report["totals"]
    if scope["name"] == "category":
        assert totals["bookings"] == 2 and totals["attributed_bookings"] == 2
        assert totals["unattributed_bookings"] == 1 and totals["unattributed_lost"] == 1
        assert totals["unattributed_quoted_lost_cents"] == 777
    else:
        assert totals["bookings"] == 2 and totals["lost"] == 2
    assert totals["quoted_lost_cents"] == 10778
    if scope["name"] == "category":
        assert totals["quoted_lost_share_cents"] == 10001
        assert totals["unknown_notice"] == 1
    else:
        assert totals["unattributed_bookings"] == 1
        assert totals["depots_with_cancellations"] == 1
        assert totals["fastest_worsening_depot"] is None
        assert totals["highest_rate_depot"] == "NORTH"
    assert report["months"][1]["bookings"] == 0
    assert report["months"][1]["cancellation_rate_percent"] is None
    if scope["name"] == "depot":
        rows = scope["rows"](report)
        assert sum(int(row["lost"]) for row in rows) == 2


def test_partial_months_and_offset_equivalence(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    # February and March cohorts: first lost 0+1, second lost 2+1, of eight.
    assert_partial_offset_totals(scope["report"], store, START, END, bookings=8, lost=4)


def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    assert_empty_trend(
        scope["report"],
        store,
        START,
        END,
        scope["entries"],
        bookings=0,
        cancellation_rate_percent=None,
        **{f"fastest_worsening_{scope['name']}": None, f"highest_rate_{scope['name']}": None},
    )


def test_validation(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    assert_trend_validation(
        scope["report"], store, START, END, filters={scope["cross_code"]: "NOPE"}
    )
