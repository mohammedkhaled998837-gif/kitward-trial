"""Maintenance backlog: aging, overdue states and priority, exact."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import audit_count, insert_asset, insert_category, insert_depot, raises_code
from kitward.errors import NotFoundError, ValidationError
from kitward.maintenance_backlog import (
    asset_backlog,
    backlog_report,
    backlog_rows,
    overdue_backlog,
)
from kitward.store import Store

AS_OF = "2026-03-15T09:00:00Z"


def _order(
    store: Store,
    asset_id: int,
    *,
    kind: str,
    status: str,
    starts_at: str,
    ends_at: str,
    created_at: str,
    cost_cents: int,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, "
        "status, cost_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (asset_id, kind, starts_at, ends_at, status, cost_cents, created_at),
    )
    return int(cursor.lastrowid or 0)


@pytest.fixture()
def world(store: Store) -> dict[str, int]:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    gen1 = insert_asset(
        store,
        "GEN-1",
        north,
        power,
        status="maintenance",
        meter_hours=1200,
        last_service_meter=1000,
        service_interval_hours=200,
    )
    gen2 = insert_asset(
        store,
        "GEN-2",
        north,
        power,
        meter_hours=500,
        last_service_meter=450,
        service_interval_hours=200,
    )
    lift1 = insert_asset(store, "LIFT-1", south, lift)
    old1 = insert_asset(store, "OLD-1", south, lift, status="retired")
    ids = {
        "overrun": _order(
            store,
            gen1,
            kind="Hydraulic leak",
            status="in_progress",
            starts_at="2026-03-10T09:00:00Z",
            ends_at="2026-03-12T09:00:00Z",
            created_at="2026-02-13T09:00:00Z",
            cost_cents=50000,
        ),
        "missed": _order(
            store,
            gen2,
            kind="service",
            status="scheduled",
            starts_at="2026-03-14T09:00:00Z",
            ends_at="2026-03-16T09:00:00Z",
            created_at="2026-03-01T09:00:00Z",
            cost_cents=20000,
        ),
        "upcoming": _order(
            store,
            lift1,
            kind="inspection",
            status="scheduled",
            starts_at="2026-03-20T09:00:00Z",
            ends_at="2026-03-21T09:00:00Z",
            created_at="2026-03-14T09:00:00Z",
            cost_cents=10000,
        ),
        "on_time": _order(
            store,
            lift1,
            kind="hydraulic LEAK",
            status="in_progress",
            starts_at="2026-03-14T09:00:00Z",
            ends_at="2026-03-17T09:00:00Z",
            created_at="2026-01-14T09:00:00Z",
            cost_cents=30000,
        ),
        "retired": _order(
            store,
            old1,
            kind="overhaul",
            status="scheduled",
            starts_at="2026-03-01T09:00:00Z",
            ends_at="2026-03-02T09:00:00Z",
            created_at="2025-12-15T09:00:00Z",
            cost_cents=70000,
        ),
        "done": _order(
            store,
            gen2,
            kind="service",
            status="done",
            starts_at="2026-03-02T09:00:00Z",
            ends_at="2026-03-03T09:00:00Z",
            created_at="2026-03-01T09:00:00Z",
            cost_cents=99900,
        ),
        "cancelled": _order(
            store,
            gen2,
            kind="service",
            status="cancelled",
            starts_at="2026-03-04T09:00:00Z",
            ends_at="2026-03-05T09:00:00Z",
            created_at="2026-03-01T09:00:00Z",
            cost_cents=88800,
        ),
        "future": _order(
            store,
            gen2,
            kind="service",
            status="scheduled",
            starts_at="2026-03-20T09:00:00Z",
            ends_at="2026-03-21T09:00:00Z",
            created_at="2026-03-16T09:00:00Z",
            cost_cents=77700,
        ),
        "starts_now": _order(
            store,
            gen2,
            kind="service",
            status="scheduled",
            starts_at=AS_OF,
            ends_at="2026-03-16T09:00:00Z",
            created_at=AS_OF,
            cost_cents=5000,
        ),
        "ends_now": _order(
            store,
            lift1,
            kind="service",
            status="in_progress",
            starts_at="2026-03-13T09:00:00Z",
            ends_at=AS_OF,
            created_at="2026-03-08T09:00:00Z",
            cost_cents=8000,
        ),
    }
    store.connection.commit()
    return ids


def test_backlog_states_aging_and_priority_exact(store: Store, world: dict[str, int]) -> None:
    before = audit_count(store)
    report = backlog_report(store, AS_OF)
    assert audit_count(store) == before  # read-only
    assert report["as_of"] == AS_OF
    assert [entry["order_id"] for entry in report["entries"]] == [
        world["overrun"],
        world["retired"],
        world["ends_now"],
        world["missed"],
        world["on_time"],
        world["starts_now"],
        world["upcoming"],
    ]
    assert [entry["rank"] for entry in report["entries"]] == [1, 2, 3, 4, 5, 6, 7]
    assert [entry["priority_score"] for entry in report["entries"]] == [
        101,
        88,
        47,
        46,
        40,
        30,
        1,
    ]
    assert [entry["priority_band"] for entry in report["entries"]] == [
        "critical",
        "critical",
        "normal",
        "normal",
        "normal",
        "normal",
        "low",
    ]
    top = report["entries"][0]
    assert top["state"] == "in_progress_overrun"
    assert top["age_days"] == 30
    assert top["age_seconds"] == 30 * 86400
    assert top["bucket"] == "days_8_30"
    assert top["overdue_days"] == 3
    assert top["overdue_seconds"] == 3 * 86400
    assert top["due_in_seconds"] is None
    assert top["planned_duration_seconds"] == 2 * 86400
    assert top["service_due"] is True
    assert top["hours_since_service"] == 200
    assert top["hours_remaining"] == 0
    assert top["priority_points"] == {
        "state": 40,
        "waiting_age": 30,
        "overdue": 6,
        "asset_off_hire": 15,
        "service_due": 10,
    }
    assert top["priority_reasons"] == [
        "state",
        "waiting_age",
        "overdue",
        "asset_off_hire",
        "service_due",
    ]
    retired = report["entries"][1]
    assert retired["state"] == "scheduled_overdue"
    assert retired["age_days"] == 90
    assert retired["bucket"] == "days_61_90"
    assert retired["overdue_days"] == 14
    assert retired["actionable"] is False
    ends_now = report["entries"][2]
    assert ends_now["state"] == "in_progress_overrun"
    assert ends_now["overdue_seconds"] == 0
    assert ends_now["age_days"] == 7
    assert ends_now["bucket"] == "days_0_7"
    missed = report["entries"][3]
    assert missed["state"] == "scheduled_overdue"
    assert missed["overdue_days"] == 1
    assert missed["service_due"] is False
    assert missed["hours_remaining"] == 150
    on_time = report["entries"][4]
    assert on_time["state"] == "in_progress"
    assert on_time["age_days"] == 60
    assert on_time["bucket"] == "days_31_60"
    assert on_time["due_in_seconds"] == 2 * 86400
    assert on_time["overdue_seconds"] == 0
    starts_now = report["entries"][5]
    assert starts_now["state"] == "scheduled_overdue"
    assert starts_now["overdue_seconds"] == 0
    assert starts_now["age_days"] == 0
    upcoming = report["entries"][6]
    assert upcoming["state"] == "scheduled_upcoming"
    assert upcoming["due_in_seconds"] == 5 * 86400
    assert upcoming["priority_points"] == {
        "state": 0,
        "waiting_age": 1,
        "overdue": 0,
        "asset_off_hire": 0,
        "service_due": 0,
    }

    totals = report["totals"]
    assert totals["open_count"] == 7
    assert totals["scheduled_count"] == 4
    assert totals["in_progress_count"] == 3
    assert totals["upcoming_count"] == 1
    assert totals["missed_start_count"] == 3
    assert totals["in_progress_on_time_count"] == 1
    assert totals["overrun_count"] == 2
    assert totals["overdue_count"] == 5
    assert totals["overdue_share_percent"] == 71.43
    assert totals["actionable_count"] == 6
    assert totals["non_actionable_count"] == 1
    assert totals["asset_count"] == 4
    assert totals["off_hire_asset_count"] == 1
    assert totals["planned_cost_cents"] == 193000
    assert totals["actionable_planned_cost_cents"] == 123000
    assert totals["oldest_age_days"] == 90
    assert totals["mean_age_days"] == 28.86
    assert totals["done_count"] == 1
    assert totals["cancelled_count"] == 1
    assert totals["not_yet_created_count"] == 1

    assert report["by_state"] == {
        "scheduled_upcoming": {"count": 1, "planned_cost_cents": 10000},
        "scheduled_overdue": {"count": 3, "planned_cost_cents": 95000},
        "in_progress": {"count": 1, "planned_cost_cents": 30000},
        "in_progress_overrun": {"count": 2, "planned_cost_cents": 58000},
    }
    assert report["by_band"] == {
        "critical": {"count": 2, "planned_cost_cents": 120000},
        "high": {"count": 0, "planned_cost_cents": 0},
        "normal": {"count": 4, "planned_cost_cents": 63000},
        "low": {"count": 1, "planned_cost_cents": 10000},
    }
    assert report["buckets"] == {
        "days_0_7": {"count": 3, "planned_cost_cents": 23000},
        "days_8_30": {"count": 2, "planned_cost_cents": 70000},
        "days_31_60": {"count": 1, "planned_cost_cents": 30000},
        "days_61_90": {"count": 1, "planned_cost_cents": 70000},
        "days_over_90": {"count": 0, "planned_cost_cents": 0},
    }
    assert report["by_depot"] == [
        {
            "depot_code": "SOUTH",
            "count": 4,
            "overdue_count": 2,
            "planned_cost_cents": 118000,
            "max_priority_score": 88,
        },
        {
            "depot_code": "NORTH",
            "count": 3,
            "overdue_count": 3,
            "planned_cost_cents": 75000,
            "max_priority_score": 101,
        },
    ]
    assert [row["category_code"] for row in report["by_category"]] == ["LIFT", "POWER"]
    assert report["by_kind"] == [
        {
            "kind": "service",
            "count": 3,
            "overdue_count": 3,
            "planned_cost_cents": 33000,
            "max_priority_score": 47,
        },
        {
            "kind": "hydraulic leak",
            "count": 2,
            "overdue_count": 1,
            "planned_cost_cents": 80000,
            "max_priority_score": 101,
        },
        {
            "kind": "inspection",
            "count": 1,
            "overdue_count": 0,
            "planned_cost_cents": 10000,
            "max_priority_score": 1,
        },
        {
            "kind": "overhaul",
            "count": 1,
            "overdue_count": 1,
            "planned_cost_cents": 70000,
            "max_priority_score": 88,
        },
    ]


def test_filters_limit_and_offset_equivalence(store: Store, world: dict[str, int]) -> None:
    north = backlog_report(store, AS_OF, depot_code="NORTH")
    assert north["totals"]["open_count"] == 3
    assert north["totals"]["planned_cost_cents"] == 75000
    lift = backlog_report(store, AS_OF, category_code="LIFT")
    assert lift["totals"]["open_count"] == 4
    leaks = backlog_report(store, AS_OF, kind="HYDRAULIC LEAK")
    assert leaks["kind"] == "hydraulic leak"
    assert [entry["order_id"] for entry in leaks["entries"]] == [
        world["overrun"],
        world["on_time"],
    ]
    unmatched = backlog_report(store, AS_OF, kind="gearbox")
    assert unmatched["entries"] == []
    assert unmatched["totals"]["open_count"] == 0
    limited = backlog_report(store, AS_OF, limit=2)
    assert limited["entry_count"] == 2
    assert limited["total_entries"] == 7
    assert limited["truncated"] is True
    assert limited["totals"]["planned_cost_cents"] == 193000
    offset = backlog_report(store, "2026-03-15T11:00:00+02:00")
    assert offset == backlog_report(store, AS_OF)
    with raises_code(NotFoundError, "depot_not_found"):
        backlog_report(store, AS_OF, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        backlog_report(store, AS_OF, category_code="STEAM")
    with raises_code(NotFoundError, "asset_not_found"):
        backlog_report(store, AS_OF, asset_code="GEN-9")


def test_overdue_action_list_and_asset_backlog(store: Store, world: dict[str, int]) -> None:
    overdue = overdue_backlog(store, AS_OF)
    assert overdue["count"] == 5
    assert overdue["planned_cost_cents"] == 153000
    assert [order["order_id"] for order in overdue["orders"]] == [
        world["overrun"],
        world["retired"],
        world["ends_now"],
        world["missed"],
        world["starts_now"],
    ]
    one_day = overdue_backlog(store, AS_OF, min_overdue_days=1)
    assert one_day["count"] == 3
    assert one_day["planned_cost_cents"] == 140000
    fourteen = overdue_backlog(store, AS_OF, min_overdue_days=14)
    assert [order["order_id"] for order in fourteen["orders"]] == [world["retired"]]
    assert overdue_backlog(store, AS_OF, min_overdue_days=15)["count"] == 0
    north = overdue_backlog(store, AS_OF, depot_code="NORTH")
    assert north["count"] == 3
    assert north["planned_cost_cents"] == 75000

    gen1 = asset_backlog(store, "GEN-1", AS_OF)
    assert gen1["count"] == 1
    assert gen1["overdue_count"] == 1
    assert gen1["planned_cost_cents"] == 50000
    assert gen1["highest_priority_score"] == 101
    quiet = asset_backlog(store, "GEN-2", "2026-02-01T09:00:00Z")
    assert quiet["count"] == 0
    assert quiet["highest_priority_score"] is None
    with raises_code(NotFoundError, "asset_not_found"):
        asset_backlog(store, "GEN-9", AS_OF)


def test_rows_flatten_exact(store: Store, world: dict[str, int]) -> None:
    rows = backlog_rows(backlog_report(store, AS_OF))
    assert len(rows) == 7
    assert rows[0] == {
        "rank": 1,
        "order_id": world["overrun"],
        "asset_code": "GEN-1",
        "depot_code": "NORTH",
        "category_code": "POWER",
        "kind": "Hydraulic leak",
        "status": "in_progress",
        "state": "in_progress_overrun",
        "starts_at": "2026-03-10T09:00:00Z",
        "ends_at": "2026-03-12T09:00:00Z",
        "age_days": 30,
        "bucket": "days_8_30",
        "overdue_days": 3,
        "planned_cost_cents": 50000,
        "priority_score": 101,
        "priority_band": "critical",
        "actionable": True,
    }
    with raises_code(ValidationError, "bad_report"):
        backlog_rows({"entries": [{"nope": 1}]})
    with raises_code(ValidationError, "bad_report"):
        backlog_rows({})


def test_empty_store_and_validation(store: Store) -> None:
    report = backlog_report(store, AS_OF)
    assert report["entries"] == []
    assert report["totals"]["open_count"] == 0
    assert report["totals"]["overdue_share_percent"] is None
    assert report["totals"]["oldest_age_days"] is None
    assert report["totals"]["mean_age_days"] is None
    assert report["by_depot"] == []
    assert overdue_backlog(store, AS_OF)["count"] == 0
    with raises_code(ValidationError, "bad_time"):
        backlog_report(store, "2026-03-15T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        backlog_report(store, datetime(2026, 3, 15, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        backlog_report(store, datetime(2026, 3, 15, 9, 0, 0, 1, tzinfo=timezone.utc))
    with raises_code(ValidationError, "bad_int"):
        backlog_report(store, AS_OF, limit=0)
    with raises_code(ValidationError, "bad_int"):
        backlog_report(store, AS_OF, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        overdue_backlog(store, AS_OF, min_overdue_days=-1)
    with raises_code(ValidationError, "bad_int"):
        overdue_backlog(store, AS_OF, min_overdue_days=10**5000)
