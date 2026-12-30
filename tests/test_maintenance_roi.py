"""Maintenance ROI: exact spend, revenue, downtime and ranking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.maintenance_roi import (
    asset_maintenance_roi,
    maintenance_roi_report,
    maintenance_roi_rows,
)
from kitward.store import Store

START = "2026-02-01T00:00:00Z"
END = "2026-03-01T00:00:00Z"  # 28 days


def _order(
    store: Store, asset_id: int, kind: str, starts: str, ends: str, status: str, cost: int
) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (asset_id, kind, starts, ends, status, cost),
    )


def _plan(store: Store, asset_id: int, name: str, *, active: int = 1) -> None:
    store.connection.execute(
        "INSERT INTO service_plans(asset_id, name, interval_days, last_done_at, active, "
        "created_at) VALUES (?, ?, 90, '2026-01-01T00:00:00Z', ?, '2026-01-01T00:00:00Z')",
        (asset_id, name, active),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "ACME")
    gen = insert_asset(store, "GEN-1", north, power, daily_rate_cents=10_000)
    saw = insert_asset(store, "SAW-1", south, tool, daily_rate_cents=5_000)
    drill = insert_asset(store, "DRILL-1", north, tool, daily_rate_cents=4_000)
    idle = insert_asset(store, "IDLE-1", south, power, daily_rate_cents=8_000)
    future = insert_asset(store, "FUTURE-1", north, power)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-03-15T00:00:00Z' WHERE id = ?", (future,)
    )
    _plan(store, gen, "annual service")
    _plan(store, saw, "blade check", active=0)
    # GEN-1: preventive (plan kind, different case) + corrective + open.
    _order(
        store, gen, "Annual Service", "2026-02-02T00:00:00Z", "2026-02-03T00:00:00Z", "done", 10_000
    )
    _order(
        store, gen, "hydraulic leak", "2026-02-10T00:00:00Z", "2026-02-12T00:00:00Z", "done", 30_000
    )
    _order(
        store, gen, "service", "2026-02-25T00:00:00Z", "2026-02-26T00:00:00Z", "scheduled", 9_999
    )
    _order(
        store, gen, "service", "2026-02-15T00:00:00Z", "2026-02-16T00:00:00Z", "cancelled", 5_555
    )
    _order(
        store, saw, "hydraulic leak", "2026-02-05T00:00:00Z", "2026-02-06T00:00:00Z", "done", 50_000
    )
    # Started before the window: downtime inside, cost recognised earlier.
    _order(store, idle, "overhaul", "2026-01-31T00:00:00Z", "2026-02-02T00:00:00Z", "done", 7_777)
    insert_returned_rental(
        store,
        1,
        customer,
        [gen],
        checked_out_at="2026-02-03T00:00:00Z",
        due_at="2026-02-13T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 1, "rental", 200_000, "2026-02-05T00:00:00Z")
    insert_charge(store, 1, "late", 10_000, "2026-02-13T00:00:00Z")
    insert_charge(store, 1, "damage", -5_000, "2026-02-13T00:00:00Z")
    insert_charge(store, 1, "cleaning", 7_000, "2026-02-13T00:00:00Z")
    insert_charge(store, 1, "other", 3_000, "2026-02-13T00:00:00Z")
    insert_returned_rental(
        store,
        2,
        customer,
        [saw],
        checked_out_at="2026-02-07T00:00:00Z",
        due_at="2026-02-09T00:00:00Z",
        deposit_held_cents=10_000,
    )
    insert_charge(store, 2, "rental", 40_000, "2026-02-07T00:00:00Z")
    insert_returned_rental(
        store,
        3,
        customer,
        [drill],
        checked_out_at="2026-02-05T00:00:00Z",
        due_at="2026-02-08T00:00:00Z",
        deposit_held_cents=20_000,
    )
    insert_charge(store, 3, "rental", 60_000, "2026-02-06T00:00:00Z")
    # Shared rental: 10,001 splits 5,001 to DRILL-1 (first by code), 5,000 to GEN-1.
    insert_returned_rental(
        store,
        4,
        customer,
        [gen, drill],
        checked_out_at="2026-02-20T00:00:00Z",
        due_at="2026-02-22T00:00:00Z",
        deposit_held_cents=70_000,
    )
    insert_charge(store, 4, "rental", 10_001, "2026-02-20T00:00:00Z")


def _by_code(report: dict) -> dict:
    return {entry["asset_code"]: entry for entry in report["assets"]}


def test_exact_roi_ranking_and_bands(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = maintenance_roi_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert report["asset_count"] == 4
    assert report["excluded_not_in_service"] == 1
    assert [e["asset_code"] for e in report["assets"]] == ["SAW-1", "GEN-1", "DRILL-1", "IDLE-1"]
    assert [e["rank"] for e in report["assets"]] == [1, 2, 3, 4]
    assert report["by_band"] == {
        "strong": 1,
        "healthy": 0,
        "marginal": 0,
        "loss_making": 1,
        "no_spend": 1,
        "idle": 1,
    }
    assets = _by_code(report)
    gen = assets["GEN-1"]
    assert gen["maintenance_orders"] == 2
    assert gen["maintenance_cost_cents"] == 40_000
    assert (gen["preventive_orders"], gen["preventive_cost_cents"]) == (1, 10_000)
    assert (gen["corrective_orders"], gen["corrective_cost_cents"]) == (1, 30_000)
    assert gen["preventive_share_percent"] == 25.0
    assert (gen["open_orders"], gen["committed_cents"]) == (1, 9_999)
    assert gen["rental_revenue_cents"] == 205_000
    assert gen["late_revenue_cents"] == 10_000
    assert gen["damage_revenue_cents"] == -5_000
    assert gen["revenue_cents"] == 210_000
    assert gen["net_cents"] == 170_000
    assert gen["maintenance_roi_percent"] == 425.0
    assert gen["band"] == "strong"
    assert gen["revenue_per_maintenance_cent"] == 5.25
    assert gen["cost_to_revenue_percent"] == 19.05
    assert gen["downtime_days"] == 3.0
    assert gen["availability_percent"] == 89.29
    assert gen["utilization_percent"] == 42.86
    assert gen["rental_count"] == 2
    assert gen["cost_per_rented_day_cents"] == 3333.33
    assert gen["mean_repair_hours"] == 36.0
    assert gen["mean_days_between_corrective"] == 25.0
    assert gen["lost_revenue_estimate_cents"] == 30_000
    assert gen["flags"] == ["corrective_dominant", "high_downtime"]

    saw = assets["SAW-1"]
    assert saw["maintenance_cost_cents"] == 50_000
    assert saw["preventive_share_percent"] == 0.0
    assert saw["revenue_cents"] == 40_000
    assert saw["net_cents"] == -10_000
    assert saw["maintenance_roi_percent"] == -20.0
    assert saw["band"] == "loss_making"
    assert saw["flags"] == ["cost_exceeds_revenue", "corrective_dominant", "no_preventive"]
    assert saw["availability_percent"] == 96.43
    assert saw["cost_per_rented_day_cents"] == 25_000.0
    assert saw["mean_days_between_corrective"] == 27.0
    assert saw["lost_revenue_estimate_cents"] == 5_000

    drill = assets["DRILL-1"]
    assert drill["maintenance_cost_cents"] == 0
    assert drill["revenue_cents"] == 65_001
    assert drill["maintenance_roi_percent"] is None
    assert drill["revenue_per_maintenance_cent"] is None
    assert drill["band"] == "no_spend"
    assert drill["availability_percent"] == 100.0
    assert drill["utilization_percent"] == 17.86

    idle = assets["IDLE-1"]
    assert idle["maintenance_orders"] == 0  # order started in January
    assert idle["maintenance_cost_cents"] == 0
    assert idle["band"] == "idle"
    assert idle["downtime_days"] == 1.0  # but it downed the asset in February
    assert idle["availability_percent"] == 96.43
    assert idle["mean_repair_hours"] is None
    assert idle["lost_revenue_estimate_cents"] == 8_000
    assert idle["flags"] == []


def test_totals_rollups_kinds_and_months_reconcile(store: Store) -> None:
    _seed(store)
    report = maintenance_roi_report(store, START, END)
    totals = report["totals"]
    assert totals["asset_count"] == 4
    assert totals["maintenance_orders"] == 3
    assert totals["maintenance_cost_cents"] == 90_000
    assert totals["preventive_cost_cents"] == 10_000
    assert totals["corrective_cost_cents"] == 80_000
    assert totals["preventive_share_percent"] == 11.11
    assert totals["revenue_cents"] == 315_001
    assert totals["net_cents"] == 225_001
    assert totals["maintenance_roi_percent"] == 250.0
    assert totals["revenue_per_maintenance_cent"] == 3.5
    assert totals["cost_to_revenue_percent"] == 28.57
    assert totals["downtime_days"] == 5.0
    assert totals["availability_percent"] == 95.54
    assert totals["utilization_percent"] == 16.96
    assert totals["rental_count"] == 4
    assert totals["cost_per_rented_day_cents"] == 4736.84
    assert totals["mean_repair_hours"] == 40.0
    assert totals["mean_days_between_corrective"] == 53.5
    assert totals["lost_revenue_estimate_cents"] == 43_000
    assert totals["loss_making_count"] == 1
    assert totals["flagged_count"] == 2
    # Asset figures sum to totals to the cent.
    for field in ("maintenance_cost_cents", "revenue_cents", "net_cents", "downtime_seconds"):
        assert sum(e[field] for e in report["assets"]) == totals[field]

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["maintenance_cost_cents"] == 40_000
    assert depots["NORTH"]["revenue_cents"] == 275_001
    assert depots["NORTH"]["maintenance_roi_percent"] == 587.5
    assert depots["NORTH"]["availability_percent"] == 94.64
    assert depots["SOUTH"]["net_cents"] == -10_000
    assert depots["SOUTH"]["maintenance_roi_percent"] == -20.0
    assert depots["SOUTH"]["downtime_days"] == 2.0

    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["maintenance_roi_percent"] == 425.0
    assert categories["TOOL"]["revenue_cents"] == 105_001
    assert categories["TOOL"]["net_cents"] == 55_001
    assert categories["TOOL"]["maintenance_roi_percent"] == 110.0
    assert categories["TOOL"]["band"] == "healthy"

    assert report["by_kind"] == [
        {
            "kind": "hydraulic leak",
            "orders": 2,
            "cost_cents": 80_000,
            "preventive_orders": 0,
            "recorded_downtime_seconds": 259_200,
        },
        {
            "kind": "Annual Service",
            "orders": 1,
            "cost_cents": 10_000,
            "preventive_orders": 1,
            "recorded_downtime_seconds": 86_400,
        },
    ]
    assert report["by_month"] == [
        {
            "month": "2026-02",
            "maintenance_orders": 3,
            "maintenance_cost_cents": 90_000,
            "revenue_cents": 315_001,
            "net_cents": 225_001,
            "maintenance_roi_percent": 250.0,
        }
    ]


def test_months_zero_filled_across_window(store: Store) -> None:
    _seed(store)
    report = maintenance_roi_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert report["by_month"] == [
        {
            "month": "2026-01",
            "maintenance_orders": 1,
            "maintenance_cost_cents": 7_777,
            "revenue_cents": 0,
            "net_cents": -7_777,
            "maintenance_roi_percent": -100.0,
        },
        {
            "month": "2026-02",
            "maintenance_orders": 3,
            "maintenance_cost_cents": 90_000,
            "revenue_cents": 315_001,
            "net_cents": 225_001,
            "maintenance_roi_percent": 250.0,
        },
        {
            "month": "2026-03",
            "maintenance_orders": 0,
            "maintenance_cost_cents": 0,
            "revenue_cents": 0,
            "net_cents": 0,
            "maintenance_roi_percent": None,
        },
    ]


def test_overlap_merged_clipped_and_mid_window_registration(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "ACME")
    mid = insert_asset(store, "MID-1", north, power, daily_rate_cents=10_000)
    edge = insert_asset(store, "EDGE-1", north, power)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (mid,)
    )
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-03-01T00:00:00Z' WHERE id = ?", (edge,)
    )
    _plan(store, mid, "deep service", active=0)  # inactive plan still classifies
    _order(
        store, mid, "Deep Service", "2026-02-16T00:00:00Z", "2026-02-20T00:00:00Z", "done", 20_000
    )
    _order(store, mid, "fault", "2026-02-18T00:00:00Z", "2026-02-22T00:00:00Z", "done", 20_000)
    _order(store, mid, "fault", "2026-02-27T00:00:00Z", "2026-03-05T00:00:00Z", "done", 10_000)
    insert_returned_rental(
        store,
        1,
        customer,
        [mid],
        checked_out_at="2026-02-20T00:00:00Z",
        due_at="2026-02-25T00:00:00Z",
        deposit_held_cents=10_000,
    )
    insert_charge(store, 1, "rental", 50_000, "2026-02-20T00:00:00Z")

    report = maintenance_roi_report(store, START, END)
    assert report["excluded_not_in_service"] == 1  # EDGE-1 registered at ends_at
    entry = report["assets"][0]
    assert entry["exposure_seconds"] == 14 * 86_400  # from registration, not window start
    assert entry["downtime_days"] == 8.0  # merged 16th-22nd (6) + clipped 27th-1st (2)
    assert entry["availability_percent"] == 42.86
    assert entry["maintenance_cost_cents"] == 50_000
    assert entry["preventive_cost_cents"] == 20_000
    assert entry["preventive_share_percent"] == 40.0
    assert entry["net_cents"] == 0
    assert entry["maintenance_roi_percent"] == 0.0
    assert entry["band"] == "marginal"
    assert entry["flags"] == ["corrective_dominant", "high_downtime"]
    assert entry["mean_repair_hours"] == 64.0
    assert entry["mean_days_between_corrective"] == 3.0
    assert entry["lost_revenue_estimate_cents"] == 80_000


def test_filters_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    north = maintenance_roi_report(store, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "DRILL-1"]
    assert north["totals"]["maintenance_cost_cents"] == 40_000
    tool = maintenance_roi_report(store, START, END, category_code="TOOL")
    assert [e["asset_code"] for e in tool["assets"]] == ["SAW-1", "DRILL-1"]
    limited = maintenance_roi_report(store, START, END, limit=1)
    assert [e["asset_code"] for e in limited["assets"]] == ["SAW-1"]
    assert limited["truncated"] is True
    assert limited["asset_count"] == 4
    assert limited["totals"]["maintenance_cost_cents"] == 90_000

    single = asset_maintenance_roi(store, "GEN-1", START, END)
    assert single["rank"] == 2
    assert single["maintenance_roi_percent"] == 425.0
    assert single["starts_at"] == START
    with raises_code(NotFoundError, "asset_not_found"):
        asset_maintenance_roi(store, "NOPE-1", START, END)
    with raises_code(ValidationError, "bad_time"):
        asset_maintenance_roi(store, "FUTURE-1", START, END)

    rows = maintenance_roi_rows(maintenance_roi_report(store, START, END))
    assert rows[0] == {
        "rank": 1,
        "asset_code": "SAW-1",
        "depot_code": "SOUTH",
        "category_code": "TOOL",
        "status": "available",
        "maintenance_orders": 1,
        "maintenance_cost_cents": 50_000,
        "preventive_cost_cents": 0,
        "corrective_cost_cents": 50_000,
        "revenue_cents": 40_000,
        "net_cents": -10_000,
        "maintenance_roi_percent": -20.0,
        "band": "loss_making",
        "availability_percent": 96.43,
        "downtime_days": 1.0,
        "lost_revenue_estimate_cents": 5_000,
    }
    for foreign in ({}, {"assets": "nope"}, {"assets": [{"x": 1}]}):
        with raises_code(ValidationError, "bad_report"):
            maintenance_roi_rows(foreign)


def test_offset_equivalence_and_empty_store(store: Store) -> None:
    _seed(store)
    plain = maintenance_roi_report(store, START, END)
    offset = maintenance_roi_report(store, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00")
    assert offset == plain
    aware = maintenance_roi_report(
        store,
        datetime(2026, 2, 1, tzinfo=timezone(timedelta(hours=2))),
        datetime(2026, 3, 1, tzinfo=timezone.utc),
    )
    # The aware start is Jan 31 22:00 UTC; the January order (Jan 31
    # 00:00) still starts before it, so recognised cost is unchanged.
    assert aware["starts_at"] == "2026-01-31T22:00:00Z"
    assert aware["totals"]["maintenance_cost_cents"] == 90_000


def test_empty_store(store: Store) -> None:
    report = maintenance_roi_report(store, START, END)
    assert report["assets"] == []
    assert report["by_depot"] == []
    assert report["totals"]["maintenance_cost_cents"] == 0
    assert report["totals"]["maintenance_roi_percent"] is None
    assert report["totals"]["availability_percent"] is None
    assert report["by_month"][0]["month"] == "2026-02"
    assert report["by_month"][0]["maintenance_roi_percent"] is None


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> str:
        return "offsetless"

    def dst(self, dt: datetime | None) -> None:
        return None


def test_validation_matrix(store: Store) -> None:
    _seed(store)
    with raises_code(ValidationError, "bad_time"):
        maintenance_roi_report(store, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        maintenance_roi_report(store, datetime(2026, 2, 1), END)  # naive
    with raises_code(ValidationError, "bad_time"):
        maintenance_roi_report(store, datetime(2026, 2, 1, tzinfo=_Offsetless()), END)
    with raises_code(ValidationError, "bad_time"):
        maintenance_roi_report(store, datetime(2026, 2, 1, microsecond=1, tzinfo=timezone.utc), END)
    with raises_code(ValidationError, "bad_window"):
        maintenance_roi_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        maintenance_roi_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        maintenance_roi_report(store, "2026-01-01T00:00:00Z", "2037-01-01T00:00:00Z")
    for bad_limit in (0, 1001, True, "3", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            maintenance_roi_report(store, START, END, limit=bad_limit)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "depot_not_found"):
        maintenance_roi_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        maintenance_roi_report(store, START, END, category_code="NOPE")
    with raises_code(ValidationError, "bad_code"):
        maintenance_roi_report(store, START, END, depot_code="bad code!")


@pytest.mark.parametrize("limit", [1, 1000])
def test_limit_bounds_accepted(store: Store, limit: int) -> None:
    _seed(store)
    assert maintenance_roi_report(store, START, END, limit=limit)["asset_count"] == 4
