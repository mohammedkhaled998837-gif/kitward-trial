"""Service compliance, exact from plan clocks and done-order gaps."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import audit_count, insert_asset, insert_category, insert_depot, raises_code
from kitward.errors import NotFoundError, ValidationError
from kitward.service_compliance import (
    asset_service_compliance,
    compliance_rows,
    service_compliance_report,
)
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"
CREATED = "2026-01-01T00:00:00Z"


def _plan(
    store: Store,
    asset_id: int,
    name: str,
    last_done_at: str,
    *,
    interval_days: int = 30,
    interval_meter: int | None = None,
    last_meter: int = 0,
    active: int = 1,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO service_plans(asset_id, name, interval_days, interval_meter, "
        "last_done_at, last_meter, active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (asset_id, name, interval_days, interval_meter, last_done_at, last_meter, active, CREATED),
    )
    return int(cursor.lastrowid or 0)


def _order(store: Store, asset_id: int, kind: str, starts_at: str, status: str) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (asset_id, kind, starts_at, starts_at.replace("T09", "T17"), status, CREATED),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")

    gen1 = insert_asset(
        store,
        "GEN-1",
        north,
        power,
        meter_hours=1200,
        service_interval_hours=500,
        last_service_meter=600,
    )
    _plan(
        store,
        gen1,
        "Oil service",
        "2026-05-17T09:00:00Z",
        interval_meter=500,
        last_meter=600,
    )
    _order(store, gen1, "Oil service", "2026-03-01T09:00:00Z", "done")
    _order(store, gen1, "Oil service", "2026-03-31T09:00:00Z", "done")
    _order(store, gen1, "Oil service", "2026-05-17T09:00:00Z", "done")

    gen2 = insert_asset(store, "GEN-2", north, power, meter_hours=300)
    _plan(store, gen2, "Inspection", "2026-06-02T09:00:00Z")
    _plan(store, gen2, "Old plan", "2026-01-01T09:00:00Z", active=0)
    _order(store, gen2, "Inspection", "2026-06-02T09:00:00Z", "done")

    drill = insert_asset(
        store,
        "DRILL-1",
        south,
        lift,
        status="maintenance",
        meter_hours=800,
        service_interval_hours=1000,
    )
    _plan(store, drill, "Greasing", "2026-05-27T09:00:00Z")

    saw = insert_asset(store, "SAW-1", south, lift, meter_hours=100)
    _plan(store, saw, "Blade check", "2026-05-22T09:00:00Z")
    _order(store, saw, "Blade check", "2026-07-02T09:00:00Z", "scheduled")

    insert_asset(
        store,
        "PUMP-1",
        south,
        power,
        meter_hours=250,
        service_interval_hours=200,
    )
    retired = insert_asset(store, "RET-1", north, power, status="retired")
    _plan(store, retired, "Oil service", "2026-01-01T09:00:00Z")
    insert_asset(store, "LOST-1", south, lift, status="lost")
    future = insert_asset(store, "FUTURE-1", north, power)
    store.connection.execute(
        "UPDATE assets SET created_at = '2027-01-01T09:00:00Z' WHERE id = ?", (future,)
    )
    _plan(store, future, "Oil service", "2026-01-01T09:00:00Z")


def test_states_exact_and_worst_first(store: Store) -> None:
    _seed(store)
    report = service_compliance_report(store, as_of=AS_OF, grace_days=7)
    assert report["as_of"] == AS_OF
    assert report["grace_days"] == 7
    assert [entry["asset_code"] for entry in report["plans"]] == [
        "GEN-1",
        "DRILL-1",
        "SAW-1",
        "GEN-2",
        "RET-1",
    ]
    by_code = {entry["asset_code"]: entry for entry in report["plans"]}

    gen1 = by_code["GEN-1"]
    assert gen1["state"] == "overdue"
    assert gen1["reasons"] == ["time", "meter"]
    assert gen1["due_at"] == "2026-06-16T09:00:00Z"
    assert gen1["overdue_seconds"] == 15 * 86_400
    assert gen1["overdue_days"] == 15.0
    assert gen1["meter_since"] == 600
    assert gen1["meter_overdue_hours"] == 100
    assert gen1["covered"] is False
    assert gen1["open_order"] is None
    # Gaps of 30 and 47 days against 30 + 7 allowed: one on time,
    # one ten days late.
    assert gen1["history"] == {
        "done_order_count": 3,
        "gaps_assessed": 2,
        "on_time_count": 1,
        "late_count": 1,
        "on_time_percent": 50.0,
        "worst_lateness_seconds": 10 * 86_400,
        "mean_gap_days": 38.5,
        "last_service_started_at": "2026-05-17T09:00:00Z",
    }

    drill = by_code["DRILL-1"]
    assert drill["state"] == "due_within_grace"
    assert drill["due_at"] == "2026-06-26T09:00:00Z"
    assert drill["overdue_days"] == 5.0
    assert drill["history"]["done_order_count"] == 0
    assert drill["history"]["on_time_percent"] is None

    saw = by_code["SAW-1"]
    assert saw["state"] == "due_covered"
    assert saw["overdue_days"] == 10.0
    assert saw["covered"] is True
    assert saw["open_order"]["status"] == "scheduled"
    assert saw["open_order"]["starts_at"] == "2026-07-02T09:00:00Z"

    gen2 = by_code["GEN-2"]
    assert gen2["state"] == "compliant"
    assert gen2["due_at"] == "2026-07-02T09:00:00Z"
    assert gen2["seconds_until_due"] == 86_400
    assert gen2["reasons"] == []

    assert by_code["RET-1"]["state"] == "not_applicable"
    assert [entry["asset_code"] for entry in report["action_required"]] == ["GEN-1", "DRILL-1"]


def test_totals_coverage_and_meter_check(store: Store) -> None:
    _seed(store)
    totals = service_compliance_report(store, as_of=AS_OF, grace_days=7)["totals"]
    assert totals["asset_count"] == 7
    assert totals["working_asset_count"] == 5
    assert totals["retired_asset_count"] == 1
    assert totals["lost_asset_count"] == 1
    assert totals["excluded_not_in_service"] == 1
    assert totals["inactive_plan_count"] == 1
    assert totals["plan_count"] == 5
    assert totals["judged_plan_count"] == 4
    assert totals["overdue_count"] == 1
    assert totals["due_within_grace_count"] == 1
    assert totals["due_covered_count"] == 1
    assert totals["compliant_count"] == 1
    assert totals["not_applicable_count"] == 1
    assert totals["compliance_percent"] == 50.0
    assert totals["on_schedule_percent"] == 25.0
    assert totals["overdue_percent"] == 25.0
    assert totals["assets_with_plan_count"] == 4
    assert totals["assets_without_plan_count"] == 1
    assert totals["plan_coverage_percent"] == 80.0
    assert totals["meter_checked_asset_count"] == 3
    assert totals["meter_due_asset_count"] == 2
    assert totals["meter_compliance_percent"] == 33.33
    assert totals["action_required_count"] == 2
    assert totals["next_due_at"] == "2026-07-02T09:00:00Z"
    assert totals["most_overdue_asset_code"] == "GEN-1"
    assert totals["done_order_count"] == 4
    assert totals["gaps_assessed"] == 2
    assert totals["historical_on_time_count"] == 1
    assert totals["historical_late_count"] == 1
    assert totals["historical_on_time_percent"] == 50.0
    assert totals["worst_lateness_seconds"] == 10 * 86_400


def test_asset_cards_and_rollups_reconcile(store: Store) -> None:
    _seed(store)
    report = service_compliance_report(store, as_of=AS_OF, grace_days=7)
    assert [entry["asset_code"] for entry in report["assets"]] == [
        "GEN-1",
        "DRILL-1",
        "SAW-1",
        "PUMP-1",
        "GEN-2",
        "LOST-1",
        "RET-1",
    ]
    assets = {entry["asset_code"]: entry for entry in report["assets"]}
    assert assets["PUMP-1"]["worst_state"] == "no_plan"
    assert assets["PUMP-1"]["meter_service_due"] is True
    assert assets["PUMP-1"]["meter_overdue_hours"] == 50
    assert assets["DRILL-1"]["hours_since_service"] == 800
    assert assets["DRILL-1"]["meter_service_due"] is False
    assert assets["GEN-2"]["hours_since_service"] is None

    for view in ("by_depot", "by_category"):
        assert sum(row["judged_plan_count"] for row in report[view]) == 4
        assert sum(row["plan_count"] for row in report[view]) == 5
    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["judged_plan_count"] == 2
    assert depots["NORTH"]["compliance_percent"] == 50.0
    assert depots["SOUTH"]["on_schedule_percent"] == 0.0
    assert depots["SOUTH"]["compliance_percent"] == 50.0
    assert depots["EAST"]["plan_count"] == 0
    assert depots["EAST"]["active"] is False
    assert depots["EAST"]["compliance_percent"] is None
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["overdue_count"] == 1
    assert categories["LIFT"]["due_covered_count"] == 1

    states = {row["state"]: row for row in report["by_state"]}
    assert [row["state"] for row in report["by_state"]] == [
        "overdue",
        "due_within_grace",
        "due_covered",
        "compliant",
        "not_applicable",
    ]
    assert states["overdue"]["share_percent"] == 25.0
    assert states["not_applicable"]["share_percent"] is None


def test_grace_moves_time_but_never_meter(store: Store) -> None:
    _seed(store)
    strict = service_compliance_report(store, as_of=AS_OF, grace_days=0)
    assert strict["totals"]["overdue_count"] == 2
    assert strict["totals"]["due_within_grace_count"] == 0
    # Twenty days of grace covers GEN-1's fifteen overdue days, but
    # the meter interval has no grace, so it stays overdue.
    generous = service_compliance_report(store, as_of=AS_OF, grace_days=20)
    by_code = {entry["asset_code"]: entry for entry in generous["plans"]}
    assert by_code["GEN-1"]["state"] == "overdue"
    assert by_code["DRILL-1"]["state"] == "due_within_grace"
    # The wider grace also re-judges history: 47 days is within 50.
    assert by_code["GEN-1"]["history"]["on_time_percent"] == 100.0
    assert by_code["GEN-1"]["history"]["worst_lateness_seconds"] == 0


def test_due_boundary_and_meter_boundary(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category, meter_hours=500)
    _plan(
        store,
        asset,
        "Oil service",
        "2026-06-01T09:00:00Z",
        interval_meter=500,
        last_meter=0,
    )
    report = service_compliance_report(store, as_of=AS_OF, grace_days=0)
    entry = report["plans"][0]
    # Exactly thirty days and exactly 500 meter hours: both due.
    assert entry["due_at"] == AS_OF
    assert entry["overdue_seconds"] == 0
    assert entry["meter_overdue_hours"] == 0
    assert entry["reasons"] == ["time", "meter"]
    assert entry["state"] == "overdue"
    with_grace = service_compliance_report(store, as_of=AS_OF, grace_days=7)
    # Meter due still wins over the time grace.
    assert with_grace["plans"][0]["state"] == "overdue"


def test_filters_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    north = service_compliance_report(store, as_of=AS_OF, grace_days=7, depot_code="NORTH")
    assert north["totals"]["judged_plan_count"] == 2
    assert [row["depot_code"] for row in north["by_depot"]] == ["NORTH"]
    lift = service_compliance_report(store, as_of=AS_OF, grace_days=7, category_code="LIFT")
    assert [entry["asset_code"] for entry in lift["plans"]] == ["DRILL-1", "SAW-1"]
    limited = service_compliance_report(store, as_of=AS_OF, grace_days=7, limit=2)
    assert [entry["asset_code"] for entry in limited["plans"]] == ["GEN-1", "DRILL-1"]
    assert limited["plans_truncated"] is True
    assert limited["totals"]["judged_plan_count"] == 4
    assert len(limited["action_required"]) == 2
    with raises_code(NotFoundError, "depot_not_found"):
        service_compliance_report(store, as_of=AS_OF, depot_code="WEST")
    with raises_code(NotFoundError, "category_not_found"):
        service_compliance_report(store, as_of=AS_OF, category_code="HEAT")

    card = asset_service_compliance(store, "GEN-1", as_of=AS_OF, grace_days=7)
    assert card["worst_state"] == "overdue"
    assert card["active_plan_count"] == 1
    assert [plan["plan_name"] for plan in card["plans"]] == ["Oil service"]
    assert card["as_of"] == AS_OF
    with raises_code(NotFoundError, "asset_not_found"):
        asset_service_compliance(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        asset_service_compliance(store, "FUTURE-1", as_of=AS_OF)

    rows = compliance_rows(service_compliance_report(store, as_of=AS_OF, grace_days=7))
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["state"] == "overdue"
    assert rows[0]["overdue_days"] == 15.0
    assert rows[0]["meter_overdue_hours"] == 100
    assert rows[0]["historical_on_time_percent"] == 50.0
    with raises_code(ValidationError, "bad_report"):
        compliance_rows({"plans": [{"plan_id": 1}]})


def test_offset_equivalence_and_read_only(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    plain = service_compliance_report(store, as_of=AS_OF, grace_days=7)
    offset = service_compliance_report(store, as_of="2026-07-01T11:00:00+02:00", grace_days=7)
    assert offset == plain
    assert audit_count(store) == before


def test_empty_store(store: Store) -> None:
    report = service_compliance_report(store, as_of=AS_OF)
    assert report["plans"] == []
    assert report["assets"] == []
    assert report["action_required"] == []
    totals = report["totals"]
    assert totals["judged_plan_count"] == 0
    assert totals["compliance_percent"] is None
    assert totals["plan_coverage_percent"] is None
    assert totals["meter_compliance_percent"] is None
    assert totals["historical_on_time_percent"] is None
    assert totals["next_due_at"] is None
    assert totals["most_overdue_asset_code"] is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"grace_days": -1},
        {"grace_days": 366},
        {"grace_days": True},
        {"limit": 0},
        {"limit": 1001},
    ],
)
def test_bad_terms_refused(store: Store, kwargs: dict[str, object]) -> None:
    _seed(store)
    with raises_code(ValidationError, "bad_int"):
        service_compliance_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]


def test_absurd_terms_and_bad_instants_refused(store: Store) -> None:
    _seed(store)
    for kwargs in ({"grace_days": 10**5000}, {"limit": 10**5000}):
        with raises_code(ValidationError, "bad_int"):
            service_compliance_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        service_compliance_report(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        service_compliance_report(store, as_of=datetime(2026, 7, 1, 9, 0, 0))
    with raises_code(ValidationError, "bad_time"):
        service_compliance_report(
            store, as_of=datetime(2026, 7, 1, 9, 0, 0, 500, tzinfo=timezone.utc)
        )
