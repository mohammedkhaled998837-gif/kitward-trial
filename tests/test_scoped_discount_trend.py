"""Category and depot discount trend: exact depth months, split, reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    assert_discount_trend_validation,
    assert_fields,
    assert_kit_trend_rows,
    assert_month_fields,
    assert_payment_totals_reconcile,
    assert_reasons,
    audit_count,
    by_code,
    empty_trend_report,
    month_field,
    raises_code,
)
from kitward.category_discount_trend import (
    category_discount_trend,
    category_discount_trend_report,
    category_discount_trend_rows,
)
from kitward.depot_discount_trend import (
    depot_discount_trend,
    depot_discount_trend_report,
    depot_discount_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_discount_world
from trend_seeders import assert_trend_limited, trend_scopes

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)

SCOPES = trend_scopes(
    (category_discount_trend_report, category_discount_trend, category_discount_trend_rows),
    (depot_discount_trend_report, depot_discount_trend, depot_discount_trend_rows),
)
EXTRAS: dict[str, dict[str, Any]] = {
    "category": {
        "codes": ["POWER", "TOOL", "EMPTYCAT"],
        "first": "POWER",
        "second": "TOOL",
        "empty": "EMPTYCAT",
        "cross_filter": {"depot_code": "NORTH"},
        "cross_missing": ("depot_not_found", {"depot_code": "NOPE"}),
        "own_filter": {"category_code": "TOOL"},
        "own_blank": {"category_code": "  "},
    },
    "depot": {
        "codes": ["NORTH", "SOUTH", "EMPTY", "EAST"],
        "first": "NORTH",
        "second": "SOUTH",
        "empty": "EMPTY",
        "cross_filter": {"category_code": "POWER"},
        "cross_missing": ("category_not_found", {"category_code": "NOPE"}),
        "own_filter": {"depot_code": "SOUTH"},
        "own_blank": {"depot_code": "  "},
    },
}


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return {**SCOPES[request.param], **EXTRAS[request.param]}


@pytest.fixture()
def world(store: Store, scope: dict[str, Any]) -> Store:
    return seed_scoped_discount_world(store, scope["name"])


def test_exact_months_trend_and_ranking(world: Store, scope: dict[str, Any]) -> None:
    before = audit_count(world)
    report = scope["report"](world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report[scope["entries"]], scope["code"]) == scope["codes"]
    entries = by_code(report[scope["entries"]], scope["code"])

    first = entries[scope["first"]]
    if scope["name"] == "depot":
        assert first["active"] is True
    assert_fields(first, rank=1, registered_asset_count=3, booked_asset_count=3)
    if scope["name"] == "category":
        assert_fields(first, registered_depot_count=1)
    assert_month_fields(first["months"], discount_cents=[19999, 20000, 30000, 40000])
    assert_month_fields(first["months"], list_cents=[120000, 100000, 100000, 100000])
    assert_fields(first, list_cents=420000, quoted_cents=310001, discount_cents=109999)
    assert_fields(first, gross_discount_cents=109999, gross_uplift_cents=0, discount_percent=26.19)
    assert_fields(first, share_of_scope_discount_percent=52.76, direction="growing")
    assert_fields(first, slope_cents_per_month=7000.3, momentum_cents=30001)
    assert_fields(first["band_counts"], shallow=1, standard=1, deep=4)
    # reservation_count counts line incidences, not distinct bookings.
    assert_fields(first, reservation_count=6, distinct_reservation_count=5)
    if scope["name"] == "category":
        assert_reasons(
            first, "discount_growing", "deep_discounts_present", "discounts_after_retirement"
        )
    else:
        assert_reasons(first, "discount_growing", "deep_discounts_present")

    second = entries[scope["second"]]
    if scope["name"] == "category":
        assert_fields(second, rank=2, registered_asset_count=2, booked_asset_count=2)
        assert_month_fields(second["months"], discount_cents=[39000, 29500, 20000, 10000])
        # No-list quoted is not uplift.
        assert_fields(second, list_cents=410000, quoted_cents=311500, discount_cents=98500)
        assert_fields(
            second, gross_discount_cents=100000, gross_uplift_cents=1000, discount_percent=24.02
        )
        assert_fields(second, share_of_scope_discount_percent=47.24, direction="declining")
        assert_fields(second, slope_cents_per_month=-9650.0, momentum_cents=-38500)
        assert_fields(second, premium_count=1, no_list_count=1, reservation_count=6)
        assert_fields(second, distinct_reservation_count=6)
        assert_reasons(second, "discount_declining", "premium_present", "no_list_present")
    else:
        assert_month_fields(second["months"], discount_cents=[40000, 30000, 20000, 10000])
        assert_fields(second, rank=2, discount_cents=100000, direction="declining")
        assert_fields(second, slope_cents_per_month=-10000.0, discount_percent=25.0)

    empty = entries[scope["empty"]]
    assert_fields(empty, rank=3, discount_cents=0, direction="insufficient_data")
    assert_reasons(empty, "no_bookings", scope["empty_reason"])

    if scope["name"] == "depot":
        east = entries["EAST"]
        assert east["active"] is False
        assert_month_fields(east["months"], discount_cents=[-1000, -500, 0, 0])
        # No-list quoted is not uplift.
        assert_fields(east, rank=4, discount_cents=-1500, gross_discount_cents=0)
        assert_fields(east, gross_uplift_cents=1000, premium_count=1, no_list_count=1)
        assert_reasons(east, "premium_present", "no_list_present", "inactive_depot_bookings")

    assert_month_fields(report["fleet_months"], discount_cents=[58999, 49500, 50000, 50000])
    totals = report["totals"]
    assert_fields(totals, discount_cents=208499, unattributed_discount_cents=-7777)
    assert_fields(totals, unattributed_quoted_cents=7777, out_of_scope_discount_cents=0)
    assert_fields(totals, window_discount_cents=200722, window_distinct_reservation_count=12)
    assert totals[scope["top"]] == scope["first"]
    # Scope + unattributed + out-of-scope reconciles per money column.
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=("list_cents", "quoted_cents", "discount_cents", "gross_discount_cents"),
    )


def test_cross_filter_and_out_of_scope(world: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](world, START, END, **scope["cross_filter"])
    # First entry in scope, second out of scope, window unchanged.
    totals = report["totals"]
    assert_fields(totals, discount_cents=109999, out_of_scope_discount_cents=98500)
    assert_fields(totals, window_discount_cents=200722)
    entries = by_code(report[scope["entries"]], scope["code"])
    # Second still listed, zero-filled.
    assert_fields(entries[scope["second"]], discount_cents=0)
    assert_fields(entries[scope["first"]], discount_cents=109999)


def test_own_filter_limit_single_and_rows(world: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](world, START, END, **scope["own_filter"])
    assert month_field(report[scope["entries"]], scope["code"]) == [scope["second"]]
    assert_fields(report[scope["entries"]][0], rank=2)  # fleet rank kept
    assert_fields(report["totals"], discount_cents=208499)  # fleet totals kept

    limited = assert_trend_limited(
        scope["report"],
        world,
        START,
        END,
        scope["entries"],
        scope["code"],
        [scope["first"], scope["second"]],
        limit=2,
    )
    assert_fields(limited["totals"], discount_cents=208499)

    single = scope["trend"](world, scope["first"], START, END)
    assert_fields(single[scope["singular"]], discount_cents=109999, rank=1)
    with raises_code(NotFoundError, scope["not_found"]):
        scope["trend"](world, "NOWHERE", START, END)

    rows_kwargs: dict[str, Any] = {"key": scope["code"]}
    if scope["name"] == "category":
        rows_kwargs["count"] = 12
    else:
        rows_kwargs["collection"] = "depots"
    assert_kit_trend_rows(
        scope["rows"],
        scope["report"](world, START, END),
        "discount_cents",
        208499,
        scope["first"],
        **rows_kwargs,
    )


def test_partial_months_offset_and_empty(
    world: Store, scope: dict[str, Any], tmp_path: Path
) -> None:
    partial = scope["report"](world, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert_month_fields(partial["fleet_months"], complete=[False, True, False])
    offset_end = "2026-05-01T02:00:00+02:00" if scope["name"] == "category" else END
    offset = scope["report"](world, "2026-01-01T02:00:00+02:00", offset_end)
    assert_fields(offset["totals"], discount_cents=208499)
    empty = empty_trend_report(tmp_path, scope["report"], START, END)
    assert empty[scope["entries"]] == []
    assert_fields(empty["totals"], discount_cents=0)
    assert empty["totals"][scope["top"]] is None


def test_validation(world: Store, scope: dict[str, Any]) -> None:
    assert_discount_trend_validation(scope["report"], world, END)
    missing_code, missing_filter = scope["cross_missing"]
    with raises_code(NotFoundError, missing_code):
        scope["report"](world, START, END, **missing_filter)
    with raises_code(ValidationError, "blank"):
        scope["report"](world, START, END, **scope["own_blank"])
