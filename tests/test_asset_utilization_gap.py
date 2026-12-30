"""Asset utilisation gap, exact from booked/downtime/idle splits."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_reservation,
    insert_returned_rental,
    insert_transfer,
    raises_code,
)
from kitward.asset_utilization_gap import (
    asset_utilization_gap,
    utilization_gap_report,
    utilization_gap_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-01-11T00:00:00Z"  # ten days
DAY = 86_400


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power, daily_rate_cents=10_000)
    gen2 = insert_asset(store, "GEN-2", north, power, daily_rate_cents=10_000)
    saw = insert_asset(store, "SAW-1", south, tool, daily_rate_cents=5_000)
    drill = insert_asset(store, "DRILL-1", south, tool, daily_rate_cents=20_000)
    insert_asset(store, "OLD-1", north, power, status="retired")
    new = insert_asset(store, "NEW-1", south, tool, daily_rate_cents=10_000)
    future = insert_asset(store, "FUTURE-1", south, tool)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-01-06T00:00:00Z' WHERE id = ?", (new,)
    )
    store.connection.execute("UPDATE assets SET created_at = ? WHERE id = ?", (END, future))
    insert_returned_rental(
        store,
        1,
        customer,
        [gen1],
        checked_out_at=START,
        due_at="2026-01-06T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        2,
        customer,
        [gen2],
        checked_out_at=START,
        due_at="2026-01-09T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        3,
        customer,
        [drill],
        checked_out_at=START,
        due_at="2026-01-07T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        4,
        customer,
        [new],
        checked_out_at="2026-01-06T00:00:00Z",
        due_at="2026-01-09T00:00:00Z",
        deposit_held_cents=0,
    )
    # Shared hire inside both generators' booked time: merged booked
    # time is unchanged, but its charge splits across the lines.
    insert_returned_rental(
        store,
        5,
        customer,
        [gen1, gen2],
        checked_out_at="2026-01-02T00:00:00Z",
        due_at="2026-01-03T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        6,
        customer,
        [],
        checked_out_at=START,
        due_at="2026-01-02T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_maintenance_order(
        store, gen1, "2026-01-06T00:00:00Z", "done", 4_000, ends_at="2026-01-08T00:00:00Z"
    )
    insert_maintenance_order(
        store, gen1, "2026-01-09T00:00:00Z", "scheduled", 1_000, ends_at="2026-01-10T00:00:00Z"
    )
    insert_maintenance_order(
        store, saw, START, "in_progress", 2_000, ends_at="2026-01-03T00:00:00Z"
    )
    insert_transfer(
        store,
        gen1,
        datetime(2026, 1, 8, tzinfo=timezone.utc),
        datetime(2026, 1, 9, tzinfo=timezone.utc),
        "received",
        from_depot_id=north,
        to_depot_id=south,
    )
    insert_transfer(
        store,
        gen1,
        datetime(2026, 1, 9, tzinfo=timezone.utc),
        datetime(2026, 1, 10, tzinfo=timezone.utc),
        "planned",
        from_depot_id=north,
        to_depot_id=south,
    )
    insert_charge(store, 1, "rental", 50_000, "2026-01-05T00:00:00Z")
    insert_charge(store, 2, "rental", 80_000, "2026-01-05T00:00:00Z")
    insert_charge(store, 3, "rental", 60_000, "2026-01-05T00:00:00Z")
    insert_charge(store, 4, "rental", 30_000, "2026-01-08T00:00:00Z")
    insert_charge(store, 5, "rental", 10_001, "2026-01-03T00:00:00Z")
    insert_charge(store, 6, "rental", 777, "2026-01-02T00:00:00Z")
    insert_charge(store, 1, "rental", 999, END)  # at the end: excluded


def _entry(report: dict, code: str) -> dict:
    return next(e for e in report["assets"] if e["asset_code"] == code)


def test_gap_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = utilization_gap_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert [e["asset_code"] for e in report["assets"]] == [
        "SAW-1",
        "GEN-1",
        "DRILL-1",
        "NEW-1",
        "GEN-2",
    ]

    gen1 = _entry(report, "GEN-1")
    assert gen1["exposure_seconds"] == 10 * DAY
    assert gen1["booked_seconds"] == 5 * DAY
    assert gen1["maintenance_seconds"] == 2 * DAY
    assert gen1["transfer_seconds"] == DAY
    assert gen1["idle_seconds"] == 2 * DAY
    assert gen1["utilisation_percent"] == 50.0
    assert gen1["target_booked_seconds"] == 7 * DAY
    assert gen1["gap_seconds"] == 2 * DAY
    assert gen1["gap_percent_points"] == 20.0
    assert gen1["gap_explained_seconds"] == 2 * DAY
    assert gen1["gap_explained_percent"] == 100.0
    assert gen1["lost_revenue_estimate_cents"] == 20_000
    assert gen1["revenue_cents"] == 55_001  # 50,000 + shared remainder 5,001
    assert gen1["potential_revenue_cents"] == 75_001
    assert gen1["hires"] == 2
    assert gen1["average_hire_days"] == 2.5
    assert gen1["additional_hires_needed"] == 1  # ceil(2 days / 2.5-day hires)
    assert gen1["scheduled_maintenance_orders"] == 1
    assert gen1["planned_transfers"] == 1
    assert gen1["band"] == "below"
    assert gen1["reasons"] == ["gap_fully_explained_by_downtime", "maintenance_heavy"]

    gen2 = _entry(report, "GEN-2")
    assert gen2["utilisation_percent"] == 80.0
    assert gen2["gap_seconds"] == 0
    assert gen2["surplus_seconds"] == DAY
    assert gen2["gap_percent_points"] == -10.0
    assert gen2["gap_explained_percent"] is None
    assert gen2["revenue_cents"] == 85_000
    assert gen2["band"] == "exceeding"
    assert gen2["reasons"] == ["above_target"]

    saw = _entry(report, "SAW-1")
    assert saw["rank"] == 1
    assert saw["booked_seconds"] == 0
    assert saw["maintenance_seconds"] == 2 * DAY
    assert saw["idle_seconds"] == 8 * DAY
    assert saw["gap_days"] == 7.0
    assert saw["gap_explained_percent"] == 28.57
    assert saw["lost_revenue_estimate_cents"] == 35_000
    assert saw["average_hire_days"] is None
    assert saw["additional_hires_needed"] is None
    assert saw["band"] == "idle"
    assert saw["reasons"] == ["no_bookings", "maintenance_heavy", "idle_majority"]

    drill = _entry(report, "DRILL-1")
    assert drill["utilisation_percent"] == 60.0
    assert drill["band"] == "near"
    assert drill["gap_seconds"] == DAY
    assert drill["lost_revenue_estimate_cents"] == 20_000

    new = _entry(report, "NEW-1")
    assert new["exposure_days"] == 5.0
    assert new["utilisation_percent"] == 60.0
    assert new["target_booked_seconds"] == 302_400  # ceil(3.5 days)
    assert new["gap_seconds"] == 43_200
    assert new["lost_revenue_estimate_cents"] == 5_000
    assert new["band"] == "insufficient_data"
    assert new["reasons"] == ["short_exposure"]

    for entry in report["assets"]:
        split = (
            entry["booked_seconds"]
            + entry["maintenance_seconds"]
            + entry["transfer_seconds"]
            + entry["idle_seconds"]
        )
        assert split == entry["exposure_seconds"]

    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["exposure_seconds"] == 45 * DAY
    assert totals["booked_seconds"] == 22 * DAY
    assert totals["maintenance_seconds"] == 4 * DAY
    assert totals["transfer_seconds"] == DAY
    assert totals["idle_seconds"] == 18 * DAY
    assert totals["utilisation_percent"] == 48.89
    assert totals["gap_seconds"] == 10 * DAY + 43_200
    assert totals["surplus_seconds"] == DAY
    assert totals["gap_asset_count"] == 4
    assert totals["lost_revenue_estimate_cents"] == 80_000
    assert totals["revenue_cents"] == 230_001
    assert totals["potential_revenue_cents"] == 310_001
    assert totals["bands"] == {
        "exceeding": 1,
        "near": 1,
        "below": 1,
        "idle": 1,
        "insufficient_data": 1,
    }
    assert totals["excluded_unrentable_assets"] == 1
    assert totals["excluded_not_in_service"] == 1
    assert totals["total_charges_cents"] == 230_778
    assert totals["reported_revenue_cents"] == 230_001
    assert totals["out_of_scope_revenue_cents"] == 0
    assert totals["unattributed_revenue_cents"] == 777
    assert totals["top_gap_asset_code"] == "SAW-1"

    north = next(r for r in report["by_depot"] if r["depot_code"] == "NORTH")
    assert north["utilisation_percent"] == 65.0
    assert north["gap_seconds"] == 2 * DAY  # GEN-2 surplus never netted
    assert north["revenue_cents"] == 140_001
    south = next(r for r in report["by_depot"] if r["depot_code"] == "SOUTH")
    assert south["utilisation_percent"] == 36.0
    assert south["lost_revenue_estimate_cents"] == 60_000
    tool = next(r for r in report["by_category"] if r["category_code"] == "TOOL")
    assert tool["asset_count"] == 3
    assert tool["gap_seconds"] == 8 * DAY + 43_200


def test_overlap_attribution_and_ignored_records(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    insert_returned_rental(
        store,
        1,
        customer,
        [gen],
        checked_out_at=START,
        due_at="2026-01-05T00:00:00Z",
        deposit_held_cents=0,
    )
    # Maintenance overlaps the hire Jan 3-5 and runs to Jan 7;
    # transfer overlaps maintenance Jan 6-7 and runs to Jan 9.
    insert_maintenance_order(
        store, gen, "2026-01-03T00:00:00Z", "done", 1_000, ends_at="2026-01-07T00:00:00Z"
    )
    insert_maintenance_order(store, gen, "2026-01-07T00:00:00Z", "cancelled", 1_000, ends_at=END)
    insert_transfer(
        store,
        gen,
        datetime(2026, 1, 6, tzinfo=timezone.utc),
        datetime(2026, 1, 9, tzinfo=timezone.utc),
        "in_transit",
        from_depot_id=north,
        to_depot_id=south,
    )
    insert_reservation(
        store,
        customer,
        [(gen, 10_000)],
        starts_at="2026-01-05T00:00:00Z",
        ends_at=END,
        status="draft",
        quoted_cents=60_000,
    )
    entry = _entry(utilization_gap_report(store, START, END), "GEN-1")
    assert entry["booked_seconds"] == 4 * DAY
    assert entry["maintenance_seconds"] == 2 * DAY  # Jan 5-7 only
    assert entry["transfer_seconds"] == 2 * DAY  # Jan 7-9 only
    assert entry["idle_seconds"] == 2 * DAY


def test_target_filters_limit_single_rows(store: Store) -> None:
    _seed(store)
    relaxed = utilization_gap_report(store, START, END, target_utilization_percent=50)
    assert _entry(relaxed, "GEN-1")["gap_seconds"] == 0
    assert _entry(relaxed, "GEN-1")["band"] == "exceeding"
    assert _entry(relaxed, "SAW-1")["gap_days"] == 5.0

    north = utilization_gap_report(store, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "GEN-2"]
    # South revenue shares are out of scope, never absorbed.
    assert north["totals"]["reported_revenue_cents"] == 140_001
    assert north["totals"]["out_of_scope_revenue_cents"] == 90_000
    tool = utilization_gap_report(store, START, END, category_code="TOOL")
    assert tool["totals"]["asset_count"] == 3

    limited = utilization_gap_report(store, START, END, limit=2)
    assert len(limited["assets"]) == 2
    assert limited["assets_truncated"] is True
    assert limited["totals"]["asset_count"] == 5

    single = asset_utilization_gap(store, "GEN-1", START, END)
    assert single["rank"] == 2
    assert single["gap_seconds"] == 2 * DAY
    retired = asset_utilization_gap(store, "OLD-1", START, END)
    assert retired["status"] == "retired"
    assert retired["gap_days"] == 7.0
    assert retired["band"] == "idle"

    rows = utilization_gap_rows(utilization_gap_report(store, START, END))
    assert rows[0]["asset_code"] == "SAW-1"
    assert rows[0]["gap_days"] == 7.0
    assert rows[-1]["band"] == "exceeding"
    with raises_code(ValidationError, "bad_report"):
        utilization_gap_rows({"assets": [{"nope": 1}]})
    with raises_code(NotFoundError, "asset_not_found"):
        asset_utilization_gap(store, "NOPE", START, END)
    with raises_code(ValidationError, "bad_time"):
        asset_utilization_gap(store, "FUTURE-1", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        utilization_gap_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        utilization_gap_report(store, START, END, category_code="NOPE")


def test_offset_equivalence_empty_and_validation(store: Store) -> None:
    _seed(store)
    offset = utilization_gap_report(store, "2026-01-01T02:00:00+02:00", "2026-01-11T02:00:00+02:00")
    assert offset["totals"] == utilization_gap_report(store, START, END)["totals"]
    aware = utilization_gap_report(
        store,
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=10),
    )
    assert aware["starts_at"] == START

    empty = utilization_gap_report(store, "2027-01-01T00:00:00Z", "2027-01-11T00:00:00Z")
    assert empty["totals"]["utilisation_percent"] == 0.0
    with raises_code(ValidationError, "bad_window"):
        utilization_gap_report(store, END, START)
    with raises_code(ValidationError, "bad_time"):
        utilization_gap_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        utilization_gap_report(store, datetime(2026, 1, 1), END)
    for target in (0, 101, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            utilization_gap_report(
                store,
                START,
                END,
                target_utilization_percent=target,  # type: ignore[arg-type]
            )
    with raises_code(ValidationError, "bad_int"):
        utilization_gap_report(store, START, END, limit=10**5000)
    with pytest.raises(ValidationError):
        utilization_gap_report(store, "2020-01-01T00:00:00Z", "2031-01-01T00:00:00Z")


def test_empty_store(store: Store) -> None:
    report = utilization_gap_report(store, START, END)
    assert report["assets"] == []
    assert report["by_depot"] == []
    assert report["totals"]["utilisation_percent"] is None
    assert report["totals"]["top_gap_asset_code"] is None
    assert report["totals"]["total_charges_cents"] == 0
