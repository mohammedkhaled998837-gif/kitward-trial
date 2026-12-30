"""Category and depot charge trend: exact charge mix, slope and reconciliation.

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
    assert_fields,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    month_field,
)
from kitward.category_charge_trend import (
    category_charge_trend,
    category_charge_trend_report,
    category_charge_trend_rows,
)
from kitward.depot_charge_trend import (
    depot_charge_trend,
    depot_charge_trend_report,
    depot_charge_trend_rows,
)
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_charge_world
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

SCOPES = trend_scopes(
    (category_charge_trend_report, category_charge_trend, category_charge_trend_rows),
    (depot_charge_trend_report, depot_charge_trend, depot_charge_trend_rows),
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
        "own_filter": {"category_code": "TOOL"},
        "own_blank": {"category_code": "  "},
        "rows_count": 12,
    },
    "depot": {
        "codes": ["NORTH", "SOUTH", "EAST", "EMPTY"],
        "first": "NORTH",
        "second": "SOUTH",
        "empty": "EMPTY",
        "active_count": "active_depot_count",
        "count": "depot_count",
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
    return seed_scoped_charge_world(store, scope["name"])


def test_exact_months_mix_trend_and_ranking(world: Store, scope: dict[str, Any]) -> None:
    before = audit_count(world)
    report = scope["report"](world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e[scope["code"]] for e in report[scope["entries"]]] == scope["codes"]
    entries = by_code(report[scope["entries"]], scope["code"])

    first = entries[scope["first"]]
    if scope["name"] == "depot":
        assert first["rank"] == 1 and first["active"] is True
    else:
        assert first["rank"] == 1
    assert first["registered_asset_count"] == 2
    if scope["name"] == "category":
        assert first["registered_depot_count"] == 1
    assert first["charged_asset_count"] == 2
    assert first["rental_count"] == 2
    assert month_field(first["months"], "extras_cents") == [1000, 1500, 3000, 7001]
    assert month_field(first["months"], "rental_cents") == [10000, 10000, 10000, 15001]
    assert month_field(first["months"], "net_charges_cents") == [11000, 11500, 13000, 22002]
    assert month_field(first["months"], "credits_cents") == [0, 500, 0, 0]
    assert month_field(first["months"], "charge_count") == [2, 3, 2, 6]
    assert month_field(first["months"], "zero_count") == [0, 0, 0, 1]
    assert month_field(first["months"], "asset_count") == [1, 1, 1, 2]
    assert month_field(first["months"], "cumulative_extras_cents") == [1000, 2500, 5500, 12501]
    assert first["gross_charges_cents"] == 58002
    assert first["credits_cents"] == 500
    assert first["net_charges_cents"] == 57502
    assert first["extras_cents"] == 12501
    assert first["late_cents"] == 10000 and first["late_charge_count"] == 4
    assert first["damage_cents"] == 3001 and first["damage_charge_count"] == 2
    assert first["cleaning_cents"] == -500
    assert first["direction"] == "growing"
    assert first["slope_cents_per_month"] == 1950.3
    assert first["share_of_scope_extras_percent"] == 51.49
    assert first["credit_rate_percent"] == 0.86
    assert first["extras_share_of_net_percent"] == 21.74
    assert first["reasons"] == ["extras_rising", "damage_present", "late_present"]

    second = entries[scope["second"]]
    if scope["name"] == "category":
        assert second["rank"] == 2
        assert second["registered_asset_count"] == 2
        assert second["registered_depot_count"] == 2
        assert month_field(second["months"], "extras_cents") == [4777, 3000, 2000, 2000]
        assert month_field(second["months"], "rental_cents") == [20000, 20000, 20000, 25000]
        assert second["net_charges_cents"] == 96777
        assert second["extras_cents"] == 11777
        assert second["rental_cents"] == 85000
        assert second["direction"] == "declining"
        assert second["slope_cents_per_month"] == -933.1
        assert_fields(
            second,
            reasons=["extras_falling", "damage_present", "late_present", "retired_asset_charges"],
        )
    else:
        assert second["rank"] == 2
        assert month_field(second["months"], "extras_cents") == [4000, 3000, 2000, 2000]
        assert second["net_charges_cents"] == 96000
        assert second["extras_cents"] == 11000
        assert second["rental_cents"] == 85000
        assert second["direction"] == "declining"
        assert second["slope_cents_per_month"] == -700.0
        assert second["reasons"] == ["extras_falling", "damage_present", "late_present"]

        east = entries["EAST"]
        assert east["active"] is False
        assert east["extras_cents"] == 777
        assert east["direction"] == "insufficient_data"
        assert east["reasons"] == ["single_active_month", "extras_heavy", "inactive_depot_charges"]

    empty = entries[scope["empty"]]
    if scope["name"] == "category":
        assert empty["charge_count"] == 0
        assert empty["reasons"] == ["no_charges", "empty_category"]
    else:
        assert empty["charge_count"] == 0 and empty["reasons"] == ["no_charges"]
    assert empty["share_of_scope_extras_percent"] == 0.0

    fleet = report["fleet_months"]
    assert month_field(fleet, "extras_cents") == [5777, 4500, 5000, 9001]
    assert month_field(fleet, "net_charges_cents") == [35777, 34500, 35000, 49002]
    assert month_field(fleet, "unattributed_extras_cents") == [8554, 0, 0, 0]
    if scope["name"] == "category":
        assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    else:
        assert month_field(fleet, "active_depot_count") == [3, 2, 2, 2]
    totals = report["totals"]
    if scope["name"] == "category":
        assert totals["category_count"] == 3 and totals["active_category_count"] == 2
    else:
        assert totals["depot_count"] == 4 and totals["active_depot_count"] == 3
    assert totals[scope["top"]] == scope["first"]
    assert totals["extras_cents"] == 24278
    assert totals["net_charges_cents"] == 154279
    assert totals["charge_count"] == 25  # line incidences
    assert totals["unattributed_extras_cents"] == 8554
    assert totals["out_of_scope_extras_cents"] == 0
    assert totals["window_extras_cents"] == 32832
    assert totals["window_net_charges_cents"] == 162833
    assert totals["window_charge_count"] == 23  # charge rows
    assert totals["window_rental_count"] == 5
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=("gross_charges_cents", "credits_cents", "net_charges_cents", "extras_cents"),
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
    assert entries[scope["first"]]["extras_cents"] == 12501
    assert entries[scope["second"]]["charge_count"] == 0  # out-of-scope lines
    if scope["name"] == "depot":
        assert entries["EAST"]["charge_count"] == 0
    totals = cross["totals"]
    assert totals["extras_cents"] == 12501
    assert totals["out_of_scope_extras_cents"] == 11777
    assert totals["unattributed_extras_cents"] == 8554
    assert totals["window_extras_cents"] == 32832

    only = scope["report"](world, START, END, **scope["own_filter"])
    assert [e[scope["code"]] for e in only[scope["entries"]]] == [scope["second"]]
    assert only[scope["entries"]][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["extras_cents"] == 24278  # totals cover the fleet

    assert_trend_limited(
        scope["report"],
        world,
        START,
        END,
        scope["entries"],
        scope["code"],
        [scope["first"]],
        limit=1,
        totals={"extras_cents": 24278},
    )

    assert_trend_single(
        scope["trend"],
        world,
        scope["second"],
        START,
        END,
        scope["singular"],
        scope["code"],
        2,
        totals={scope["top"]: scope["first"]},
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
        scope["first"],
        1,
        scope["rows_count"],
        sums={"extras_cents": 24278, "net_charges_cents": 154279},
    )


def test_partial_months_offsets_and_empty_store(
    world: Store, scope: dict[str, Any], tmp_path: Path
) -> None:
    assert_trend_partial(scope["report"], world, "extras_cents", [0, 4500, 5000])

    assert_trend_offset_exact(
        scope["report"],
        world,
        START,
        END,
        "2026-01-01T05:30:00+05:30",
        "2026-05-01T05:30:00+05:30",
        "2026-01-01T00:00:00Z",
    )

    fresh = Store.open(tmp_path / "fresh.db")
    empty = scope["report"](fresh, START, END)
    fresh.close()
    assert empty[scope["entries"]] == [] and empty[scope["count"]] == 0
    assert empty["totals"][scope["top"]] is None
    assert empty["totals"]["extras_cents"] == 0
    assert month_field(empty["fleet_months"], "extras_cents") == [0, 0, 0, 0]


def test_validation(world: Store, scope: dict[str, Any]) -> None:
    assert_trend_validation(
        scope["report"],
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        blank=scope["own_blank"],
        broken_tz=True,
    )
