"""Maintenance forecast: plan clocks, meter trend, history-priced estimates."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import insert_asset, insert_category, insert_depot, raises_code, set_asset_status
from kitward.errors import NotFoundError, ValidationError
from kitward.maintenance import complete_maintenance, schedule_maintenance
from kitward.maintenance_forecast import forecast_rows, maintenance_forecast
from kitward.meter_log import record_reading
from kitward.service_plans import create_plan, deactivate_plan
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


def instant(month: int, day: int, hour: int = 9) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def done_order(
    store: Store, actor: str, asset: str, kind: str, month: int, day: int, cost: int
) -> None:
    order = schedule_maintenance(
        store, actor, asset, kind, instant(month, day), instant(month, day + 1)
    )
    complete_maintenance(store, actor, int(order["id"]), cost_cents=cost)


@pytest.fixture()
def world(store: Store, actor: str) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    category = insert_category(store, "POWER")
    insert_asset(store, "GEN-1", north, category)
    insert_asset(store, "GEN-2", north, category)
    insert_asset(store, "DRILL-1", south, category)
    insert_asset(store, "SAW-1", south, category)

    # Completed history the estimates price from.
    done_order(store, actor, "GEN-1", "oil service", 1, 5, 10000)
    done_order(store, actor, "GEN-1", "Oil Service", 1, 20, 12001)
    done_order(store, actor, "SAW-1", "hydraulic service", 1, 10, 8000)
    done_order(store, actor, "DRILL-1", "brake repair", 1, 12, 5000)

    # Plans first, so each plan clock starts at meter zero; readings
    # afterwards move the meters and build the trends.
    create_plan(store, actor, "GEN-1", "oil service", 30, 100, instant(2, 10))
    create_plan(store, actor, "GEN-2", "hydraulic service", 90, 50, instant(2, 20))
    create_plan(store, actor, "DRILL-1", "annual inspection", 10, 20, instant(2, 1))
    create_plan(store, actor, "SAW-1", "major overhaul", 365, None, instant(2, 1))
    paint = create_plan(store, actor, "GEN-1", "paint", 5, None, instant(2, 1))
    deactivate_plan(store, actor, int(paint["id"]))

    record_reading(store, actor, "GEN-1", 0, at=instant(2, 1))
    record_reading(store, actor, "GEN-1", 40, at=instant(2, 21))
    record_reading(store, actor, "GEN-2", 0, at=instant(2, 1))
    record_reading(store, actor, "GEN-2", 25, at=instant(2, 11))
    record_reading(store, actor, "DRILL-1", 25, at=instant(2, 15))

    # An open order of the plan's kind already covers the drill.
    schedule_maintenance(store, actor, "DRILL-1", "annual inspection", instant(3, 5), instant(3, 6))
    return store


def test_forecast_entries_exact(world: Store) -> None:
    report = maintenance_forecast(world, as_of=AS_OF, within_days=30)
    assert report["as_of"] == "2026-03-01T09:00:00Z"
    assert report["horizon_end"] == "2026-03-31T09:00:00Z"
    entries = report["entries"]
    assert [row["asset_code"] for row in entries] == ["DRILL-1", "GEN-2", "GEN-1"]

    drill, gen2, gen1 = entries
    # Overdue by both clocks; the earlier time instant binds, the open
    # order covers it, and the estimate falls back to any kind on the
    # asset because no inspection was ever completed anywhere.
    assert drill["forecast_due_at"] == "2026-02-11T09:00:00Z"
    assert drill["time_due_at"] == "2026-02-11T09:00:00Z"
    assert drill["meter_due_at"] == "2026-03-01T09:00:00Z"
    assert drill["basis"] == "time"
    assert drill["status"] == "overdue"
    assert drill["reasons"] == ["time", "meter"]
    assert drill["days_until_due"] == -18
    assert drill["meter_since"] == 25
    assert drill["meter_remaining"] == -5
    assert drill["trend_readings"] == 1
    assert drill["trend_hours_per_day"] is None
    assert drill["estimated_cost_cents"] == 5000
    assert drill["estimate_basis"] == "asset_any"
    assert drill["estimate_samples"] == 1
    assert drill["covering_order_status"] == "scheduled"
    assert drill["actionable"] is True

    # Time due is in May, but 25 meter hours remain at 2.5 hours a
    # day, so the meter projection binds on 11 March. No hydraulic
    # history on this asset; the fleet's one job prices it.
    assert gen2["time_due_at"] == "2026-05-21T09:00:00Z"
    assert gen2["meter_due_at"] == "2026-03-11T09:00:00Z"
    assert gen2["forecast_due_at"] == "2026-03-11T09:00:00Z"
    assert gen2["basis"] == "meter"
    assert gen2["status"] == "upcoming"
    assert gen2["reasons"] == []
    assert gen2["days_until_due"] == 10
    assert gen2["trend_readings"] == 2
    assert gen2["trend_hours"] == 25
    assert gen2["trend_hours_per_day"] == 2.5
    assert gen2["estimated_cost_cents"] == 8000
    assert gen2["estimate_basis"] == "fleet_kind"
    assert gen2["covering_order_id"] is None

    # The time clock binds here: 60 meter hours remain at 2 a day,
    # projecting 31 March, after the 12 March time due. The estimate
    # is the half-up mean of the asset's two oil services, kinds
    # matching case-insensitively.
    assert gen1["time_due_at"] == "2026-03-12T09:00:00Z"
    assert gen1["meter_due_at"] == "2026-03-31T09:00:00Z"
    assert gen1["forecast_due_at"] == "2026-03-12T09:00:00Z"
    assert gen1["basis"] == "time"
    assert gen1["trend_hours_per_day"] == 2.0
    assert gen1["estimated_cost_cents"] == 11001
    assert gen1["estimate_basis"] == "asset_kind"
    assert gen1["estimate_samples"] == 2
    assert gen1["last_cost_cents"] == 12001


def test_forecast_summary_exact(world: Store) -> None:
    report = maintenance_forecast(world, as_of=AS_OF, within_days=30)
    assert report["count"] == 3
    assert report["overdue_count"] == 1
    assert report["due_count"] == 0
    assert report["upcoming_count"] == 2
    assert report["covered_count"] == 1
    assert report["actionable_count"] == 3
    assert report["estimated_total_cents"] == 24001
    # The covered drill is already committed spend, not uncovered.
    assert report["estimated_uncovered_cents"] == 19001
    assert report["unknown_estimate_count"] == 0
    # The saw's overhaul is forecast next year; the inactive paint
    # plan is not counted anywhere.
    assert report["beyond_horizon_count"] == 1
    assert report["unforecastable_count"] == 0
    assert report["by_depot"] == [
        {"depot_code": "NORTH", "count": 2, "estimated_cost_cents": 19001},
        {"depot_code": "SOUTH", "count": 1, "estimated_cost_cents": 5000},
    ]


def test_horizon_boundary_is_inclusive(world: Store) -> None:
    # GEN-2 falls due exactly ten days out.
    report = maintenance_forecast(world, as_of=AS_OF, within_days=10)
    assert [row["asset_code"] for row in report["entries"]] == ["DRILL-1", "GEN-2"]
    assert report["beyond_horizon_count"] == 2
    report = maintenance_forecast(world, as_of=AS_OF, within_days=9)
    assert [row["asset_code"] for row in report["entries"]] == ["DRILL-1"]
    assert report["beyond_horizon_count"] == 3


def test_asset_filter_and_iso_as_of(world: Store) -> None:
    report = maintenance_forecast(
        world, as_of="2026-03-01T11:00:00+02:00", within_days=30, asset_code="GEN-1"
    )
    assert report["as_of"] == "2026-03-01T09:00:00Z"
    assert [row["asset_code"] for row in report["entries"]] == ["GEN-1"]
    assert report["beyond_horizon_count"] == 0


def test_meter_only_due_at_as_of(store: Store, actor: str) -> None:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "PLANT")
    insert_asset(store, "GEN-1", depot, category)
    create_plan(store, actor, "GEN-1", "oil service", 365, 10, instant(2, 1))
    record_reading(store, actor, "GEN-1", 10, at=instant(2, 20))
    report = maintenance_forecast(store, as_of=AS_OF, within_days=0)
    assert report["count"] == 1
    entry = report["entries"][0]
    assert entry["status"] == "due"
    assert entry["basis"] == "meter"
    assert entry["reasons"] == ["meter"]
    assert entry["forecast_due_at"] == "2026-03-01T09:00:00Z"
    # No completed history anywhere: no estimate is invented.
    assert entry["estimated_cost_cents"] is None
    assert entry["estimate_basis"] == "none"
    assert entry["last_cost_cents"] is None
    assert report["unknown_estimate_count"] == 1
    assert report["estimated_total_cents"] == 0


def test_no_trend_and_zero_rate_do_not_project(store: Store, actor: str) -> None:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "PLANT")
    insert_asset(store, "GEN-1", depot, category)
    insert_asset(store, "GEN-2", depot, category)
    create_plan(store, actor, "GEN-1", "oil service", 20, 100, instant(2, 20))
    create_plan(store, actor, "GEN-2", "oil service", 20, 100, instant(2, 20))
    record_reading(store, actor, "GEN-1", 30, at=instant(2, 25))
    record_reading(store, actor, "GEN-2", 10, at=instant(2, 1))
    record_reading(store, actor, "GEN-2", 10, at=instant(2, 21))
    report = maintenance_forecast(store, as_of=AS_OF, within_days=30)
    by_code = {row["asset_code"]: row for row in report["entries"]}
    # One reading is not a trend; a flat meter is a zero rate. Both
    # fall back to the time clock alone.
    assert by_code["GEN-1"]["meter_due_at"] is None
    assert by_code["GEN-1"]["trend_readings"] == 1
    assert by_code["GEN-2"]["meter_due_at"] is None
    assert by_code["GEN-2"]["trend_readings"] == 2
    assert by_code["GEN-2"]["trend_hours"] == 0
    assert by_code["GEN-2"]["trend_hours_per_day"] is None
    assert by_code["GEN-1"]["forecast_due_at"] == "2026-03-12T09:00:00Z"


def test_retired_asset_listed_not_actionable(world: Store) -> None:
    set_asset_status(world, "GEN-1", "retired")
    report = maintenance_forecast(world, as_of=AS_OF, within_days=30)
    gen1 = next(row for row in report["entries"] if row["asset_code"] == "GEN-1")
    assert gen1["actionable"] is False
    assert gen1["asset_status"] == "retired"
    assert report["actionable_count"] == 2
    # Only GEN-2 is both actionable and uncovered now.
    assert report["estimated_uncovered_cents"] == 8000
    assert report["estimated_total_cents"] == 24001


def test_unforecastable_plan_counted(store: Store, actor: str) -> None:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "PLANT")
    insert_asset(store, "GEN-1", depot, category)
    create_plan(
        store,
        actor,
        "GEN-1",
        "oil service",
        30,
        None,
        datetime(9999, 12, 20, 9, 0, tzinfo=UTC),
    )
    report = maintenance_forecast(store, as_of=AS_OF, within_days=30)
    assert report["count"] == 0
    assert report["unforecastable_count"] == 1
    assert report["beyond_horizon_count"] == 0


def test_projection_rounds_up_to_whole_second(store: Store, actor: str) -> None:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "PLANT")
    insert_asset(store, "GEN-1", depot, category)
    create_plan(store, actor, "GEN-1", "oil service", 365, 11, instant(2, 1))
    # 10 hours over 3 days; 1 hour remains, projecting 0.3 days =
    # 25920 seconds exactly. A second plan asset checks the ceiling:
    # 10 hours over 7 days leaves 1 hour projecting 60480 seconds.
    record_reading(store, actor, "GEN-1", 0, at=instant(2, 1))
    record_reading(store, actor, "GEN-1", 10, at=instant(2, 4))
    report = maintenance_forecast(store, as_of=AS_OF, within_days=30)
    assert report["entries"][0]["meter_due_at"] == "2026-03-01T16:12:00Z"
    assert report["entries"][0]["trend_hours_per_day"] == 3.33


def test_validation_matrix(world: Store) -> None:
    with raises_code(ValidationError, "bad_int"):
        maintenance_forecast(world, as_of=AS_OF, within_days=-1)
    with raises_code(ValidationError, "bad_int"):
        maintenance_forecast(world, as_of=AS_OF, within_days=True)
    with raises_code(ValidationError, "bad_int"):
        maintenance_forecast(world, as_of=AS_OF, within_days=3651)
    with raises_code(ValidationError, "bad_int"):
        maintenance_forecast(world, as_of=AS_OF, trend_window_days=0)
    with raises_code(ValidationError, "bad_time"):
        maintenance_forecast(world, as_of=datetime(2026, 3, 1, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        maintenance_forecast(world, as_of="2026-03-01T09:00:00.500Z")
    with raises_code(NotFoundError, "asset_not_found"):
        maintenance_forecast(world, as_of=AS_OF, asset_code="NOPE-1")


def test_read_only_and_rows(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = maintenance_forecast(world, as_of=AS_OF, within_days=30)
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    rows = forecast_rows(report)
    assert rows[1] == {
        "forecast_due_at": "2026-03-11T09:00:00Z",
        "asset_code": "GEN-2",
        "depot_code": "NORTH",
        "name": "hydraulic service",
        "status": "upcoming",
        "basis": "meter",
        "meter_remaining": 25,
        "trend_hours_per_day": 2.5,
        "estimated_cost_cents": 8000,
        "estimate_basis": "fleet_kind",
        "covering_order_id": None,
        "actionable": True,
    }
    with raises_code(ValidationError, "bad_report"):
        forecast_rows({"entries": "nope"})
