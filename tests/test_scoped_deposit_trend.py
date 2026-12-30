"""Category and depot deposit trend: exact custody movement, slope, reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    assert_direction_counts,
    assert_month_fields,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    empty_trend_report,
    entry_codes,
    month_field,
)
from kitward.category_deposit_trend import (
    category_deposit_trend,
    category_deposit_trend_report,
    category_deposit_trend_rows,
)
from kitward.depot_deposit_trend import (
    depot_deposit_trend,
    depot_deposit_trend_report,
    depot_deposit_trend_rows,
)
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_deposit_world
from trend_seeders import (
    assert_trend_limited,
    assert_trend_offset_exact,
    assert_trend_partial,
    assert_trend_rows_exact,
    assert_trend_single,
    assert_trend_unknown,
    trend_scopes,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
RECONCILE_KEYS = ("taken_cents", "refunded_cents", "net_movement_cents")

SCOPES = trend_scopes(
    (category_deposit_trend_report, category_deposit_trend, category_deposit_trend_rows),
    (depot_deposit_trend_report, depot_deposit_trend, depot_deposit_trend_rows),
)
EXTRAS: dict[str, dict[str, Any]] = {
    "category": {
        "codes": ["TOOL", "POWER", "EMPTYCAT"],
        "first": "POWER",
        "second": "TOOL",
        "top_code": "TOOL",
        "active_count": "active_category_count",
        "count": "category_count",
        "count_value": 3,
        "active_value": 2,
        "cross_filter": {"depot_code": "NORTH"},
        "own_filter": {"category_code": "POWER"},
        "own_blank": {"category_code": "  "},
        "rows_count": 12,
    },
    "depot": {
        "codes": ["NORTH", "SOUTH", "EAST", "EMPTY"],
        "first": "NORTH",
        "second": "SOUTH",
        "top_code": "NORTH",
        "active_count": "active_depot_count",
        "count": "depot_count",
        "count_value": 4,
        "active_value": 3,
        "cross_filter": {"category_code": "POWER"},
        "own_filter": {"depot_code": "SOUTH"},
        "own_blank": {"depot_code": "  "},
        "rows_count": 16,
    },
}


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return {**SCOPES[request.param], **EXTRAS[request.param]}


@pytest.fixture()
def world(store: Store, scope: dict[str, Any]) -> Store:
    return seed_scoped_deposit_world(store, scope["name"])


def test_exact_months_movement_trend_and_ranking(world: Store, scope: dict[str, Any]) -> None:
    before = audit_count(world)
    report = scope["report"](world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e[scope["code"]] for e in report[scope["entries"]]] == scope["codes"]
    entries = by_code(report[scope["entries"]], scope["code"])

    if scope["name"] == "category":
        tool = entries["TOOL"]
        assert tool["rank"] == 1
        assert tool["registered_asset_count"] == 2
        assert tool["registered_depot_count"] == 2
        assert tool["deposit_asset_count"] == 2
        assert tool["rental_count"] == 6
        assert tool["retired_asset_deposit"] is True
        assert month_field(tool["months"], "taken_cents") == [47777, 30000, 20000, 15000]
        assert month_field(tool["months"], "refunded_cents") == [0, 0, 0, 5000]
        assert month_field(tool["months"], "net_movement_cents") == [47777, 30000, 20000, 10000]
        assert month_field(tool["months"], "deposit_count") == [2, 1, 1, 2]
        assert month_field(tool["months"], "refund_count") == [0, 0, 0, 1]
        assert_month_fields(
            tool["months"], cumulative_net_movement_cents=[47777, 77777, 97777, 107777]
        )
        assert tool["taken_cents"] == 112777
        assert tool["refunded_cents"] == 5000
        assert tool["net_movement_cents"] == 107777
        assert tool["direction"] == "declining"
        assert tool["slope_cents_per_month"] == -12333.1
        assert tool["share_of_scope_taken_percent"] == 51.79
        assert tool["refund_rate_percent"] == 4.43
        assert tool["reasons"] == ["custody_shrinking", "retired_asset_deposits"]

        power = entries["POWER"]
        assert power["rank"] == 2
        assert power["registered_asset_count"] == 2
        assert power["registered_depot_count"] == 1
        assert power["deposit_asset_count"] == 2
        assert power["rental_count"] == 5
        assert month_field(power["months"], "taken_cents") == [10000, 20000, 30000, 45001]
        assert month_field(power["months"], "refunded_cents") == [0, 5000, 5000, 10000]
        assert month_field(power["months"], "net_movement_cents") == [10000, 15000, 25000, 35001]
        assert month_field(power["months"], "deposit_count") == [1, 1, 1, 2]
        assert month_field(power["months"], "refund_rate_percent") == [0.0, 25.0, 16.67, 22.22]
        assert power["taken_cents"] == 105001
        assert power["refunded_cents"] == 20000
        assert power["net_movement_cents"] == 85001
        assert power["direction"] == "growing"
        assert power["slope_cents_per_month"] == 8500.3
        assert power["share_of_scope_taken_percent"] == 48.21
        assert power["refund_rate_percent"] == 19.05
        assert power["reasons"] == ["custody_growing"]

        empty = entries["EMPTYCAT"]
        assert empty["deposit_count"] == 0
        assert empty["reasons"] == ["no_deposits", "empty_category"]
        assert empty["share_of_scope_taken_percent"] == 0.0
        assert empty["refund_rate_percent"] is None

    else:
        north = entries["NORTH"]
        assert north["rank"] == 1 and north["active"] is True
        assert north["registered_asset_count"] == 2
        assert north["deposit_asset_count"] == 2
        assert north["rental_count"] == 5
        assert month_field(north["months"], "taken_cents") == [10000, 20000, 30000, 45001]
        assert month_field(north["months"], "refunded_cents") == [0, 5000, 5000, 10000]
        assert month_field(north["months"], "net_movement_cents") == [10000, 15000, 25000, 35001]
        assert month_field(north["months"], "deposit_count") == [1, 1, 1, 2]
        assert month_field(north["months"], "refund_count") == [0, 1, 1, 1]
        assert_month_fields(
            north["months"], cumulative_net_movement_cents=[10000, 25000, 50000, 85001]
        )
        assert month_field(north["months"], "refund_rate_percent") == [0.0, 25.0, 16.67, 22.22]
        assert north["taken_cents"] == 105001
        assert north["refunded_cents"] == 20000
        assert north["net_movement_cents"] == 85001
        assert north["direction"] == "growing"
        assert north["slope_cents_per_month"] == 8500.3
        assert north["share_of_scope_taken_percent"] == 48.21
        assert north["refund_rate_percent"] == 19.05
        assert north["reasons"] == ["custody_growing"]

        south = entries["SOUTH"]
        assert south["rank"] == 2
        assert month_field(south["months"], "taken_cents") == [40000, 30000, 20000, 15000]
        assert month_field(south["months"], "net_movement_cents") == [40000, 30000, 20000, 10000]
        assert south["taken_cents"] == 105000
        assert south["refunded_cents"] == 5000
        assert south["net_movement_cents"] == 100000
        assert south["direction"] == "declining"
        assert south["slope_cents_per_month"] == -10000.0
        assert south["reasons"] == ["custody_shrinking"]

        east = entries["EAST"]
        assert east["active"] is False
        assert east["taken_cents"] == 7777 and east["refunded_cents"] == 0
        assert east["direction"] == "insufficient_data"
        assert east["reasons"] == ["single_active_month", "zero_refunds", "inactive_depot_deposits"]
        empty = entries["EMPTY"]
        assert empty["deposit_count"] == 0 and empty["reasons"] == ["no_deposits"]
        assert empty["share_of_scope_taken_percent"] == 0.0
        assert empty["refund_rate_percent"] is None

    fleet = report["fleet_months"]
    assert month_field(fleet, "taken_cents") == [57777, 50000, 50000, 60001]
    assert month_field(fleet, "refunded_cents") == [0, 5000, 5000, 15000]
    assert month_field(fleet, "net_movement_cents") == [57777, 45000, 45000, 45001]
    assert month_field(fleet, "unattributed_taken_cents") == [8554, 0, 0, 0]
    assert month_field(fleet, "unattributed_refunded_cents") == [0, 8554, 0, 0]
    if scope["name"] == "category":
        assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    else:
        assert month_field(fleet, "active_depot_count") == [3, 2, 2, 2]
    totals = report["totals"]
    assert totals[scope["count"]] == scope["count_value"]
    assert totals[scope["active_count"]] == scope["active_value"]
    assert totals[scope["top"]] == scope["top_code"]
    assert totals["taken_cents"] == 217778
    assert totals["refunded_cents"] == 25000
    assert totals["net_movement_cents"] == 192778
    assert totals["deposit_count"] == 11  # line incidences
    assert totals["refund_count"] == 4
    assert totals["unattributed_taken_cents"] == 8554
    assert totals["unattributed_refunded_cents"] == 8554
    assert totals["out_of_scope_taken_cents"] == 0
    assert totals["window_taken_cents"] == 226332
    assert totals["window_refunded_cents"] == 33554
    assert totals["window_net_movement_cents"] == 192778
    assert totals["window_rental_count"] == 11
    assert totals["window_deposit_rental_count"] == 11
    assert totals["window_refund_payment_count"] == 5
    assert totals["ordinary_refund_count"] == 1
    assert totals["ordinary_refund_cents"] == 1234
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=RECONCILE_KEYS
    )
    assert_direction_counts(
        totals,
        growing=1,
        stable=0,
        declining=1,
        insufficient_data=1 if scope["name"] == "category" else 2,
    )


def test_filters_limit_single_and_rows(world: Store, scope: dict[str, Any]) -> None:
    cross = scope["report"](world, START, END, **scope["cross_filter"])
    entries = by_code(cross[scope["entries"]], scope["code"])
    assert entries[scope["first"]]["taken_cents"] == 105001
    assert entries[scope["second"]]["deposit_count"] == 0  # out-of-scope lines
    if scope["name"] == "depot":
        assert entries["EAST"]["deposit_count"] == 0
    totals = cross["totals"]
    assert totals["taken_cents"] == 105001
    assert totals["refunded_cents"] == 20000
    assert totals["out_of_scope_taken_cents"] == 112777
    assert totals["out_of_scope_refunded_cents"] == 5000
    assert totals["unattributed_taken_cents"] == 8554
    assert totals["window_taken_cents"] == 226332
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=RECONCILE_KEYS
    )

    only = scope["report"](world, START, END, **scope["own_filter"])
    assert entry_codes(only, scope["entries"], scope["code"]) == [
        scope["own_filter"][scope["code"]]
    ]
    assert only[scope["entries"]][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["taken_cents"] == 217778  # totals cover the fleet

    assert_trend_limited(
        scope["report"],
        world,
        START,
        END,
        scope["entries"],
        scope["code"],
        [scope["top_code"]],
        limit=1,
        totals={"taken_cents": 217778},
    )

    assert_trend_single(
        scope["trend"],
        world,
        scope["own_filter"][scope["code"]],
        START,
        END,
        scope["singular"],
        scope["code"],
        2,
        totals={scope["top"]: scope["top_code"]},
    )
    assert_trend_unknown(
        world,
        START,
        END,
        "NOWHERE",
        single=scope["trend"],
        entity=scope["singular"],
        report=scope["report"],
        filters=(scope["name"], scope["other"]),
    )

    assert_trend_rows_exact(
        scope["rows"],
        scope["report"](world, START, END),
        scope["entries"],
        scope["code"],
        scope["top_code"],
        1,
        scope["rows_count"],
        sums={"taken_cents": 217778, "net_movement_cents": 192778},
    )


def test_partial_months_offsets_and_empty_store(
    world: Store, scope: dict[str, Any], tmp_path: Path
) -> None:
    partial = assert_trend_partial(scope["report"], world, "taken_cents", [0, 50000, 50000])
    assert month_field(partial["fleet_months"], "refunded_cents") == [0, 5000, 0]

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
    assert empty["totals"]["taken_cents"] == 0
    assert month_field(empty["fleet_months"], "taken_cents") == [0, 0, 0, 0]


def test_validation(world: Store, scope: dict[str, Any]) -> None:
    assert_trend_validation(
        scope["report"],
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        blank=scope["own_blank"],
        broken_tz=True,
    )
