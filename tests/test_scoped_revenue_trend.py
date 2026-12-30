"""Category and depot revenue trend: exact monthly figures and reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    OffsetlessTz,
    assert_direction_counts,
    assert_month_fields,
    audit_count,
    entry_codes,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_depots,
    insert_reservation,
    insert_returned_rental,
    raises_code,
)
from kitward.category_revenue_trend import (
    category_revenue_trend,
    category_revenue_trend_report,
    category_revenue_trend_rows,
)
from kitward.depot_revenue_trend import (
    depot_revenue_trend,
    depot_revenue_trend_report,
    depot_revenue_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single, trend_scopes

START = "2026-01-01T00:00:00Z"
END = "2026-05-01T00:00:00Z"

SCOPES = trend_scopes(
    (category_revenue_trend_report, category_revenue_trend, category_revenue_trend_rows),
    (depot_revenue_trend_report, depot_revenue_trend, depot_revenue_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def _hire(
    store: Store,
    customer_id: int,
    asset_ids: list[int],
    at: str,
    charges: list[tuple[str, int, str]],
) -> None:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10000) for asset_id in asset_ids],
        starts_at=at,
        ends_at="2027-01-01T09:00:00Z",
        status="fulfilled",
        quoted_cents=10000,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation_id, at, at, at, at),
    )
    rental_id = int(cursor.lastrowid or 0)
    for kind, cents, charged_at in charges:
        insert_charge(store, rental_id, kind, cents, charged_at)
    store.connection.commit()


def _by_code(report: dict[str, Any], scope: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row[scope["code"]]: row for row in report[scope["entries"]]}


def seed_world(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        """Jan-Apr 2026: POWER and TOOLS split one hire, then diverge.

        Rental 1 (GEN-1 POWER at NORTH + DRILL-1 TOOLS at SOUTH) bills
        30,001 in January and a -1,001 damage credit in February, so the
        remainder cent lands on GEN-1 by depot-then-asset order. Rental 2
        (DRILL-1) bills TOOLS 20,000 in February and 10,000 in March;
        rental 3 (GEN-1) bills POWER 5,000 in March; rental 4 has no lines
        and bills 777 unattributed in February. Charges in December and
        May sit outside the window. EMPTY holds no assets.
        """
        north, south = insert_depots(store, "NORTH", "SOUTH")
        power = insert_category(store, "POWER")
        tools = insert_category(store, "TOOLS")
        insert_category(store, "EMPTY")
        customer = insert_customer(store, "CUST-1")
        gen = insert_asset(store, "GEN-1", north, power)
        drill = insert_asset(store, "DRILL-1", south, tools)
        insert_asset(store, "SAW-1", south, tools)
        insert_returned_rental(
            store,
            1,
            customer,
            [gen, drill],
            checked_out_at="2026-01-05T09:00:00Z",
            due_at="2026-01-07T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_returned_rental(
            store,
            2,
            customer,
            [drill],
            checked_out_at="2026-02-03T09:00:00Z",
            due_at="2026-02-05T09:00:00Z",
            deposit_held_cents=20000,
        )
        insert_returned_rental(
            store,
            3,
            customer,
            [gen],
            checked_out_at="2026-03-03T09:00:00Z",
            due_at="2026-03-04T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_returned_rental(
            store,
            4,
            customer,
            [],
            checked_out_at="2026-02-10T09:00:00Z",
            due_at="2026-02-11T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 1, "rental", 30001, "2026-01-05T09:00:00Z")
        insert_charge(store, 1, "damage", -1001, "2026-02-06T09:00:00Z")
        insert_charge(store, 2, "rental", 20000, "2026-02-03T09:00:00Z")
        insert_charge(store, 2, "rental", 10000, "2026-03-03T09:00:00Z")
        insert_charge(store, 3, "rental", 5000, "2026-03-03T10:00:00Z")
        insert_charge(store, 4, "other", 777, "2026-02-10T09:00:00Z")
        insert_charge(store, 1, "rental", 99999, "2025-12-31T09:00:00Z")
        insert_charge(store, 1, "rental", 88888, "2026-05-01T00:00:00Z")


@pytest.fixture()
def world(store: Store, scope: dict[str, Any]) -> Store:
    if scope["name"] == "depot":
        north, south = insert_depots(store, "NORTH", "SOUTH")
        east = insert_depot(store, "EAST", active=0)
        power = insert_category(store, "POWER")
        gen = insert_asset(store, "GEN-1", north, power)
        drill = insert_asset(store, "DRILL-1", south, power)
        insert_asset(store, "SAW-1", east, power)
        customer = insert_customer(store, "ACME")
        for month, north_cents, south_cents in (
            ("01", 10000, 40000),
            ("02", 20000, 30000),
            ("03", 30000, 20000),
            ("04", 40000, 10000),
        ):
            at = f"2026-{month}-10T09:00:00Z"
            _hire(store, customer, [gen], at, [("rental", north_cents, at)])
            _hire(store, customer, [drill], at, [("rental", south_cents, at)])
        _hire(store, customer, [], "2026-02-10T09:00:00Z", [("other", 777, "2026-02-10T09:00:00Z")])
        _hire(
            store, customer, [], "2026-03-10T09:00:00Z", [("other", -777, "2026-03-10T09:00:00Z")]
        )
        return store
    return store


def test_exact_trend_and_reconciliation(store: Store, scope: dict[str, Any], world: Store) -> None:
    if scope["name"] == "category":
        seed_world(store, scope)
        before = audit_count(store)
        report = scope["report"](store, START, END)
        assert audit_count(store) == before  # read-only
        assert entry_codes(report, scope["entries"], scope["code"]) == [
            "TOOLS",
            "POWER",
            "unattributed",
            "EMPTY",
        ]
        entries = _by_code(report, scope)

        tools = entries["TOOLS"]
        assert tools["rank"] == 1 and tools["asset_count"] == 2
        assert [m["net_cents"] for m in tools["months"]] == [15000, 19500, 10000, 0]
        assert tools["gross_revenue_cents"] == 45000
        assert tools["credits_cents"] == 500
        assert tools["net_cents"] == 44500
        assert tools["core_cents"] == 45000 and tools["friction_cents"] == -500
        assert tools["rental_cents"] == 45000 and tools["damage_cents"] == -500
        assert tools["charge_count"] == 4 and tools["rental_count"] == 2
        assert tools["net_share_percent"] == 68.7
        assert tools["net_per_asset_cents"] == 22250.0
        assert tools["credit_rate_percent"] == 1.11
        assert tools["mean_monthly_net_cents"] == 11125.0
        assert tools["slope_cents_per_month"] == -5450.0
        assert tools["direction"] == "declining"
        assert tools["first_half_net_cents"] == 34500
        assert tools["second_half_net_cents"] == 10000
        assert tools["momentum_cents"] == -24500
        assert tools["momentum_percent"] == -71.01
        assert tools["first_half_share_percent"] == 69.31
        assert tools["second_half_share_percent"] == 66.67
        assert tools["share_change_points"] == -2.64
        assert tools["volatility_cents"] == 7248.92
        assert tools["coefficient_of_variation_percent"] == 65.16
        assert tools["peak_month"] == "2026-02" and tools["peak_net_cents"] == 19500
        assert tools["trough_month"] == "2026-04" and tools["trough_net_cents"] == 0
        assert tools["active_month_count"] == 3
        assert tools["reasons"] == ["declining", "volatile"]

        first = entries["POWER"]
        assert first["rank"] == 2 and first["asset_count"] == 1
        # Remainder cents: January 15,001 to POWER, February -501.
        assert [m["net_cents"] for m in first["months"]] == [15001, -501, 5000, 0]
        assert first["gross_revenue_cents"] == 20001
        assert first["credits_cents"] == 501
        assert first["net_cents"] == 19500
        assert first["net_share_percent"] == 30.1
        assert first["net_per_asset_cents"] == 19500.0
        assert first["credit_rate_percent"] == 2.5
        assert first["slope_cents_per_month"] == -3950.2
        assert first["direction"] == "declining"
        assert first["momentum_cents"] == -9500
        assert first["momentum_percent"] == -65.52
        assert first["first_half_share_percent"] == 29.13
        assert first["second_half_share_percent"] == 33.33
        assert first["share_change_points"] == 4.2
        assert first["volatility_cents"] == 6229.34
        assert first["coefficient_of_variation_percent"] == 127.78
        assert first["peak_month"] == "2026-01" and first["peak_net_cents"] == 15001
        assert first["trough_month"] == "2026-02" and first["trough_net_cents"] == -501
        assert first["reasons"] == ["declining", "volatile"]
        february = first["months"][1]
        assert february["gross_revenue_cents"] == 0
        assert february["credits_cents"] == 501
        assert february["cumulative_net_cents"] == 14500
        assert february["change_cents"] == -15502
        assert february["change_percent"] == -103.34
        assert february["share_of_fleet_net_percent"] == -2.53
        assert february["credit_rate_percent"] is None
        assert february["friction_share_percent"] is None
        assert february["charge_count"] == 1 and february["rental_count"] == 1

        unattributed = entries["unattributed"]
        assert unattributed["net_cents"] == 777
        assert unattributed["asset_count"] == 0
        assert unattributed["net_per_asset_cents"] is None
        assert unattributed["direction"] == "insufficient_data"
        assert unattributed["reasons"] == ["volatile"]

        empty = entries["EMPTY"]
        assert empty["net_cents"] == 0 and empty["charge_count"] == 0
        assert empty["direction"] == "insufficient_data"
        assert empty["peak_month"] is None and empty["trough_month"] is None
        assert empty["reasons"] == ["no_revenue", scope["empty_reason"]]

        fleet = report["fleet_months"]
        assert [m["net_cents"] for m in fleet] == [30001, 19776, 15000, 0]
        assert [m["cumulative_net_cents"] for m in fleet] == [30001, 49777, 64777, 64777]
        assert fleet[1]["change_cents"] == -10225
        assert fleet[1]["change_percent"] == -34.08
        assert [m[scope["active_count"]] for m in fleet] == [2, 2, 2, 0]
        assert all(m["complete"] for m in fleet)
        # Category months reconcile to fleet months cent-for-cent.
        for index, fleet_month in enumerate(fleet):
            assert (
                sum(e["months"][index]["net_cents"] for e in entries.values())
                == (fleet_month["net_cents"])
            )

        totals = report["totals"]
        assert totals[scope["count"]] == 3 and totals["entry_count"] == 4
        assert totals[scope["active_count"]] == 2 and totals["month_count"] == 4
        assert totals["gross_revenue_cents"] == 65778
        assert totals["credits_cents"] == 1001
        assert totals["net_cents"] == 64777
        assert totals["core_cents"] == 65001
        assert totals["friction_cents"] == -1001
        assert totals["other_cents"] == 777
        assert totals["rental_cents"] == 65001 and totals["damage_cents"] == -1001
        assert totals["charge_count"] == 6
        assert totals["unattributed_net_cents"] == 777
        assert_direction_counts(totals, improving=0, stable=0, declining=2, insufficient_data=2)
        assert totals[scope["top"]] == "TOOLS"
        assert report["truncated"] is False
    else:
        before = audit_count(world)
        report = scope["report"](world, START, END)
        assert audit_count(world) == before
        rows = {entry[scope["code"]]: entry for entry in report[scope["entries"]]}
        first, second = rows["NORTH"], rows["SOUTH"]
        assert [month["net_cents"] for month in first["months"]] == [10000, 20000, 30000, 40000]
        assert first["net_cents"] == second["net_cents"] == 100000
        assert first["rank"] == 1 and second["rank"] == 2
        assert first["direction"] == "improving" and second["direction"] == "declining"
        assert first["slope_cents_per_month"] == 10000.0
        assert first["intercept_cents"] == 10000.0
        assert second["slope_cents_per_month"] == -10000.0
        assert first["momentum_cents"] == 40000 and first["momentum_percent"] == 133.33
        assert second["momentum_cents"] == -40000 and second["momentum_percent"] == -57.14
        assert first["mean_monthly_net_cents"] == 25000.0
        assert first["volatility_cents"] == 11180.34
        assert first["coefficient_of_variation_percent"] == 44.72
        assert first["peak_month"] == "2026-04" and first["trough_month"] == "2026-01"
        assert first["growth_streak_months"] == 3 and second["decline_streak_months"] == 3
        assert first["net_share_percent"] == 50.0
        assert first["first_half_share_percent"] == 29.77
        assert first["second_half_share_percent"] == 70.55
        assert first["share_change_points"] == 40.78
        assert second["share_change_points"] == -39.23
        assert "share_falling" in second["reasons"] and "declining" in second["reasons"]
        assert_month_fields(first["months"], share_of_fleet_net_percent=[20.0, 39.39, 60.95, 80.0])
        assert first["months"][-1]["cumulative_net_cents"] == 100000
        assert first["core_cents"] == 100000 and first["rental_cents"] == 100000
        east = rows["EAST"]
        assert east["direction"] == "insufficient_data" and east["rank"] == 4
        assert east["reasons"] == ["no_revenue", "inactive_depot"]
        unattributed = rows["unattributed"]
        assert unattributed["net_cents"] == 0
        assert unattributed["gross_revenue_cents"] == unattributed["credits_cents"] == 777
        assert unattributed["direction"] == "declining"
        assert "credits_high" in unattributed["reasons"]
        fleet = report["fleet_months"]
        assert [month["net_cents"] for month in fleet] == [50000, 50777, 49223, 50000]
        assert [month["change_percent"] for month in fleet] == [None, 1.55, -3.06, 1.58]
        assert [month[scope["active_count"]] for month in fleet] == [2, 2, 2, 2]
        totals = report["totals"]
        assert totals["gross_revenue_cents"] == 200777
        assert totals["credits_cents"] == 777
        assert totals["net_cents"] == 200000
        assert totals["charge_count"] == 10
        assert totals["rental_cents"] == 200000 and totals["other_cents"] == 0
        assert totals["unattributed_net_cents"] == 0
        assert_direction_counts(totals, improving=1, stable=0, declining=2, insufficient_data=1)
        assert totals[scope["top"]] == "NORTH"
        assert sum(entry["net_cents"] for entry in report[scope["entries"]]) == totals["net_cents"]


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_limit_filter_single_and_rows(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    assert_trend_limited(
        scope["report"],
        store,
        START,
        END,
        scope["entries"],
        scope["code"],
        ["TOOLS", "POWER"],
        limit=2,
        totals={"net_cents": 64777},
    )

    filtered = scope["report"](store, START, END, category_code="POWER")
    assert [e[scope["code"]] for e in filtered[scope["entries"]]] == ["POWER"]
    assert filtered[scope["entries"]][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["net_cents"] == 64777

    assert_trend_single(
        scope["trend"],
        store,
        "unattributed",
        START,
        END,
        "category",
        scope["code"],
        3,
        totals={"top_category": "TOOLS"},
    )

    rows = scope["rows"](scope["report"](store, START, END))
    assert len(rows) == 16  # four entries, four months each
    power_feb = next(r for r in rows if r[scope["code"]] == "POWER" and r["month"] == "2026-02")
    assert power_feb["net_cents"] == -501 and power_feb["rank"] == 2
    assert power_feb["direction"] == "declining"

    with raises_code(NotFoundError, scope["not_found"]):
        scope["report"](store, START, END, category_code="NOPE")
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({scope["entries"]: [{scope["code"]: "POWER"}]})
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({})


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_cross_scoped_split_exact(store: Store, scope: dict[str, Any]) -> None:
    first, second = insert_depots(store, "NORTH", "SOUTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", first, power)
    drill = insert_asset(store, "DRILL-1", second, power)
    customer = insert_customer(store, "ACME")
    at = "2026-02-10T09:00:00Z"
    _hire(
        store,
        customer,
        [drill, gen],
        at,
        [("rental", 30001, at), ("damage", -1001, at), ("other", 1, at)],
    )
    report = scope["report"](store, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    rows = {entry[scope["code"]]: entry for entry in report[scope["entries"]]}
    # Remainder cents land on the first line by depot code: NORTH.
    assert rows["NORTH"]["gross_revenue_cents"] == 15002
    assert rows["NORTH"]["credits_cents"] == 501
    assert rows["NORTH"]["net_cents"] == 14501
    assert rows["NORTH"]["core_cents"] == 15001
    assert rows["NORTH"]["friction_cents"] == -501
    assert rows["SOUTH"]["gross_revenue_cents"] == 15000
    assert rows["SOUTH"]["credits_cents"] == 500
    assert rows["SOUTH"]["net_cents"] == 14500
    # The one-cent charge leaves SOUTH a zero share, still touched.
    assert rows["SOUTH"]["other_cents"] == 0
    assert rows["SOUTH"]["charge_count"] == 3
    assert rows["SOUTH"]["rental_count"] == 1
    assert rows["NORTH"]["direction"] == "insufficient_data"
    assert rows["NORTH"]["slope_cents_per_month"] is None
    assert report["totals"]["net_cents"] == 29001
    assert report["totals"]["charge_count"] == 3
    assert report["fleet_months"][0]["charge_count"] == 3


def test_partial_months_offset_and_empty_store(
    store: Store, scope: dict[str, Any], world: Store
) -> None:
    if scope["name"] == "category":
        empty = scope["report"](store, START, END)
        assert empty[scope["entries"]] == [] and empty["totals"]["net_cents"] == 0
        assert empty["totals"][scope["top"]] is None
        assert [m["net_cents"] for m in empty["fleet_months"]] == [0, 0, 0, 0]

        seed_world(store, scope)
        partial = scope["report"](store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
        assert [m["month"] for m in partial["months"]] == ["2026-01", "2026-02", "2026-03"]
        assert [m["complete"] for m in partial["months"]] == [False, True, False]
        # January's charge predates the window; February and early March stay.
        assert partial["totals"]["net_cents"] == 19776 + 15000

        offset = scope["report"](store, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00")
        assert offset["starts_at"] == START and offset["ends_at"] == END
        assert offset["totals"]["net_cents"] == 64777
    else:
        report = scope["report"](world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
        assert [month["complete"] for month in report["months"]] == [False, False]
        assert report["totals"]["net_cents"] == 50777
        single = scope["trend"](world, "SOUTH", START, END)
        assert single["depot"]["rank"] == 2
        assert single["totals"]["net_cents"] == 200000
        filtered = scope["report"](world, START, END, depot_code="unattributed")
        assert [entry[scope["code"]] for entry in filtered[scope["entries"]]] == ["unattributed"]
        assert filtered["totals"]["net_cents"] == 200000
        limited = assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["NORTH"],
            limit=1,
            totals={"net_cents": 200000},
        )
        rows = scope["rows"](limited)
        assert len(rows) == 4
        assert rows[0][scope["code"]] == "NORTH" and rows[0]["month"] == "2026-01"
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({})
        with pytest.raises(NotFoundError):
            scope["trend"](world, "NOPE", START, END)


def test_validation_matrix(store: Store, scope: dict[str, Any], world: Store) -> None:
    if scope["name"] == "category":
        seed_world(store, scope)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](store, END, START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](store, START, START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](store, "2026-01-01T00:00:00Z", "2037-01-01T00:00:00Z")
        with raises_code(ValidationError, "bad_time"):
            scope["report"](store, "2026-01-01T00:00:00.500Z", END)
        with raises_code(ValidationError, "bad_time"):
            scope["report"](store, datetime(2026, 1, 1), END)

        with raises_code(ValidationError, "bad_time"):
            scope["report"](store, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), END)
        for bad_limit in (0, -1, 1001, True):
            with raises_code(ValidationError, "bad_int"):
                scope["report"](store, START, END, limit=bad_limit)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](store, START, END, limit=10**5000)
        with pytest.raises(ValidationError):
            scope["report"](store, START, END, category_code="")
    else:
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, END, START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, START, "2037-01-01T00:00:00Z")
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, START, END, limit=10**5000)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, START, END, limit=True)
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, "2026-01-01T00:00:00.500Z", END)

        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), END)
        offset = scope["report"](
            world, datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2))), END
        )
        assert offset["starts_at"] == "2025-12-31T22:00:00Z"


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_empty(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, START, END)
    assert report[scope["entries"]] == []
    assert report["totals"]["net_cents"] == 0
    assert report["totals"][scope["top"]] is None
    assert len(report["fleet_months"]) == 4
    with pytest.raises(NotFoundError):
        scope["report"](store, START, END, depot_code="unattributed")
