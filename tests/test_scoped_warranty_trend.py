"""Category and depot warranty trend: exact cohorts, outcomes, reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    assert_fields,
    assert_kit_trend_partial_offset,
    assert_kit_trend_rows,
    assert_month_fields,
    assert_trend_validation_with_tz,
    assert_warranty_fleet_totals,
    audit_count,
    by_code,
    corrupt_warranty_marker,
    empty_trend_report,
    month_field,
    raises_code,
    seed_warranty_trend_world,
)
from kitward.category_warranty_trend import (
    category_warranty_trend,
    category_warranty_trend_report,
    category_warranty_trend_rows,
)
from kitward.depot_warranty_trend import (
    depot_warranty_trend,
    depot_warranty_trend_report,
    depot_warranty_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_unknown, trend_scopes

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)

SCOPES = trend_scopes(
    (category_warranty_trend_report, category_warranty_trend, category_warranty_trend_rows),
    (depot_warranty_trend_report, depot_warranty_trend, depot_warranty_trend_rows),
)
EXTRAS: dict[str, dict[str, Any]] = {
    "category": {
        "codes": ["POWER", "TOOL", "EMPTYCAT"],
        "first": "POWER",
        "second": "TOOL",
        "empty": "EMPTYCAT",
        "active_count": "active_category_count",
        "count": "category_count",
        "cross_filter": {"depot_code": "NORTH"},
        "cross_codes": ["POWER", "EMPTYCAT", "TOOL"],
        "cross_claimed": 112000,
        "cross_out": 100000,
        "own_filter": {"category_code": "TOOL"},
    },
    "depot": {
        "codes": ["NORTH", "SOUTH", "EAST"],
        "first": "NORTH",
        "second": "SOUTH",
        "empty": "EAST",
        "active_count": "active_depot_count",
        "count": "depot_count",
        "cross_filter": {"category_code": "TOOL"},
        "cross_codes": ["SOUTH", "EAST", "NORTH"],
        "cross_claimed": 100000,
        "cross_out": 112000,
        "own_filter": {"depot_code": "SOUTH"},
    },
}


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return {**SCOPES[request.param], **EXTRAS[request.param]}


@pytest.fixture()
def world(store: Store, scope: dict[str, Any]) -> Store:
    if scope["name"] == "category":
        return seed_warranty_trend_world(store, empty_category=True)
    return seed_warranty_trend_world(store, east=True)


def test_exact_months_trend_and_ranking(world: Store, scope: dict[str, Any]) -> None:
    before = audit_count(world)
    report = scope["report"](world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report[scope["entries"]], scope["code"]) == scope["codes"]
    entries = by_code(report[scope["entries"]], scope["code"])

    first = entries[scope["first"]]
    if scope["name"] == "depot":
        assert first["active"] is True
        assert_fields(first, rank=1, registered_asset_count=3, claimed_asset_count=3)
    else:
        assert_fields(first, rank=1, registered_asset_count=3, registered_depot_count=1)
        assert_fields(first, claimed_asset_count=3, claim_count=6, claimed_cents=112000)
    assert_month_fields(
        first["months"],
        claimed_cents=[15000, 27000, 30000, 40000],
        claim_count=[2, 2, 1, 1],
        claimed_asset_count=[2, 2, 1, 1],
        approved_cents=[10000, 22000, 0, 0],
        open_claimed_cents=[5000, 0, 0, 40000],
        shortfall_cents=[0, 5000, 30000, 0],
        cumulative_claimed_cents=[15000, 42000, 72000, 112000],
    )
    if scope["name"] == "depot":
        assert_fields(first, claim_count=6, claimed_cents=112000, open_count=2)
        assert_fields(first, approved_count=3, rejected_count=1, resolved_claimed_cents=67000)
        assert_fields(first, approved_cents=32000, shortfall_cents=35000, full_approval_count=2)
        assert_fields(first, partial_approval_count=1, zero_approval_count=0, document_count=6)
    else:
        assert_fields(first, open_count=2, approved_count=3, rejected_count=1)
        assert_fields(first, resolved_claimed_cents=67000, approved_cents=32000)
        assert_fields(first, shortfall_cents=35000, full_approval_count=2)
        assert_fields(first, partial_approval_count=1, zero_approval_count=0)
        assert_fields(first, document_count=6)  # distinct/month, summed
    assert_fields(first, average_claimed_cents=18666.67, approval_rate_percent=75.0)
    assert_fields(first, rejection_rate_percent=25.0, recovery_percent=47.76)
    assert_fields(first, open_share_percent=40.18, average_resolution_days=10.5)
    assert_fields(first, share_of_scope_claimed_percent=52.83, direction="growing")
    assert_fields(first, slope_cents_per_month=7800.0, mean_monthly_claimed_cents=28000.0)
    assert_fields(first, momentum_cents=28000, momentum_percent=66.67)
    assert_fields(first, peak_month="2026-04", trough_month="2026-01")
    assert_fields(
        first,
        reasons=[
            "claims_growing",
            "open_claims_present",
            "rejected_claims_present",
            "partial_approvals_present",
            "low_recovery",
        ],
    )

    second = entries[scope["second"]]
    if scope["name"] == "category":
        assert_fields(second, rank=2, registered_asset_count=2, registered_depot_count=1)
        assert_fields(second, claimed_asset_count=1)
        assert month_field(second["months"], "claimed_cents") == [40000, 30000, 20000, 10000]
        assert_fields(second, direction="declining", slope_cents_per_month=-10000.0)
        assert_fields(second, approved_cents=60000, shortfall_cents=40000)  # zero approval, full
        assert_fields(second, full_approval_count=3, zero_approval_count=1)
        assert_fields(second, recovery_percent=60.0, average_resolution_days=15.0)
        assert_fields(second, share_of_scope_claimed_percent=47.17)
    else:
        assert_fields(second, rank=2, registered_asset_count=2, claimed_asset_count=1)
        assert_month_fields(second["months"], claimed_cents=[40000, 30000, 20000, 10000])
        assert_fields(second, direction="declining", slope_cents_per_month=-10000.0)
        assert_fields(second, approved_cents=60000, shortfall_cents=40000, full_approval_count=3)
        assert_fields(second, zero_approval_count=1, recovery_percent=60.0)
        assert_fields(second, average_resolution_days=15.0, share_of_scope_claimed_percent=47.17)
    assert second["reasons"] == ["claims_declining", "zero_approvals_present"]

    empty = entries[scope["empty"]]
    if scope["name"] == "depot":
        assert empty["active"] is False
    assert empty["average_claimed_cents"] is None
    assert empty["recovery_percent"] is None
    if scope["name"] == "category":
        assert_fields(empty, rank=3, registered_asset_count=0, registered_depot_count=0)
        assert_fields(empty, claim_count=0, direction="insufficient_data")
        assert empty["reasons"] == ["no_claims", "empty_category"]
    else:
        assert_fields(empty, rank=3, registered_asset_count=0, claim_count=0)
        assert_fields(empty, direction="insufficient_data", reasons=["no_claims", "empty_depot"])


def test_fleet_totals_reconciliation_and_unreadable(world: Store, scope: dict[str, Any]) -> None:
    corrupt_warranty_marker(world)
    report = scope["report"](world, START, END)
    assert_warranty_fleet_totals(report)
    assert_month_fields(
        report["fleet_months"], claimed_asset_count=[3, 3, 2, 2], **{scope["active_count"]: [2] * 4}
    )
    assert report["totals"][scope["count"]] == 3
    assert report["totals"][scope["active_count"]] == 2
    assert_fields(
        report["totals"],
        direction_counts={"growing": 1, "stable": 0, "declining": 1, "insufficient_data": 1},
    )


def test_filters_limit_single_rows_and_current_home(world: Store, scope: dict[str, Any]) -> None:
    cross = scope["report"](world, START, END, **scope["cross_filter"])
    assert month_field(cross[scope["entries"]], scope["code"]) == scope["cross_codes"]
    assert_fields(
        cross["totals"],
        claimed_cents=scope["cross_claimed"],
        out_of_scope_claimed_cents=scope["cross_out"],
    )
    assert_fields(cross["totals"], window_claimed_cents=212000)
    zeroed = by_code(cross[scope["entries"]], scope["code"])[
        scope["second"] if scope["name"] == "category" else scope["first"]
    ]
    assert zeroed["claimed_cents"] == 0  # zero-filled under the filter
    assert zeroed["reasons"] == ["no_claims"]

    own_only = scope["report"](world, START, END, **scope["own_filter"])
    assert month_field(own_only[scope["entries"]], scope["code"]) == [scope["second"]]
    assert own_only[scope["entries"]][0]["rank"] == 2  # fleet rank kept
    assert own_only["totals"]["claimed_cents"] == 212000  # fleet totals kept

    limited = assert_trend_limited(
        scope["report"],
        world,
        START,
        END,
        scope["entries"],
        scope["code"],
        [scope["first"]],
        limit=1,
        totals={"claimed_cents": 212000},
    )
    assert_fields(limited["totals"], claimed_cents=212000)

    single = scope["trend"](world, scope["second"], START, END)
    assert single[scope["singular"]]["rank"] == 2
    assert single[scope["singular"]]["claimed_cents"] == 100000
    assert single["totals"]["window_claimed_cents"] == 212000
    with raises_code(NotFoundError, scope["not_found"]):
        scope["trend"](world, "NOPE", START, END)
    with raises_code(ValidationError, "blank"):
        scope["trend"](world, "  ", START, END)

    rows_kwargs: dict[str, Any] = {"key": scope["code"], "count": 12}
    if scope["name"] == "depot":
        rows_kwargs["collection"] = "depots"
    assert_kit_trend_rows(
        scope["rows"],
        scope["report"](world, START, END),
        "claimed_cents",
        212000,
        scope["first"],
        **rows_kwargs,
    )

    # Current register: moving SAW-1 moves its whole history.
    if scope["name"] == "category":
        home_row = world.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
        assert home_row is not None
        with world.transaction() as conn:
            conn.execute(
                "UPDATE assets SET category_id = ? WHERE code = 'SAW-1'", (int(home_row["id"]),)
            )
        moved = scope["report"](world, START, END)
        entries = by_code(moved[scope["entries"]], scope["code"])
        assert_fields(entries["POWER"], claimed_cents=212000, claimed_asset_count=4)
        assert_fields(entries["POWER"], registered_depot_count=2)
        assert entries["TOOL"]["claimed_cents"] == 0
        assert entries["TOOL"]["reasons"] == ["no_claims"]
    else:
        home_row = world.fetch_one("SELECT id FROM depots WHERE code = 'NORTH'")
        assert home_row is not None
        with world.transaction() as conn:
            conn.execute(
                "UPDATE assets SET depot_id = ? WHERE code = 'SAW-1'", (int(home_row["id"]),)
            )
        moved = scope["report"](world, START, END)
        entries = by_code(moved[scope["entries"]], scope["code"])
        assert_fields(entries["NORTH"], claimed_cents=212000, claimed_asset_count=4)
        assert_fields(entries["SOUTH"], claimed_cents=0, reasons=["no_claims"])


def test_partial_offset_empty_and_validation(
    world: Store, scope: dict[str, Any], tmp_path: Path
) -> None:
    partial = assert_kit_trend_partial_offset(scope["report"], world, END, "claimed_cents", 212000)
    first = by_code(partial[scope["entries"]], scope["code"])[scope["first"]]
    assert month_field(first["months"], "claimed_cents") == [0, 27000]

    empty = empty_trend_report(tmp_path, scope["report"], START, END)
    assert empty[scope["entries"]] == []
    assert_fields(empty["totals"], claimed_cents=0, window_claim_count=0)
    assert_fields(empty["totals"], unreadable_records=0)

    assert_trend_validation_with_tz(scope["report"], world, END)
    assert_trend_unknown(
        world, START, END, "NOPE", report=scope["report"], filters=(scope["name"], scope["other"])
    )
