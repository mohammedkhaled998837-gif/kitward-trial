"""Category maintenance budgets: exact spend, pacing and projection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import CREATED, insert_asset, insert_category, insert_depot, raises_code
from kitward import maintenance_budget
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-02-01T00:00:00Z"
END = "2026-03-01T00:00:00Z"
AS_OF = "2026-02-15T00:00:00Z"
BUDGETS: dict[str, Any] = {
    "POWER": {"preventive_cents": 50_000, "corrective_cents": 60_000},
    "TOOL": 20_000,
}


def _order(
    store: Store, asset_id: int, kind: str, starts_at: str, status: str, cost_cents: int
) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (asset_id, kind, starts_at, "2026-03-02T00:00:00Z", status, cost_cents, CREATED),
    )


def _plan(store: Store, asset_id: int, name: str, *, active: int = 1) -> None:
    store.connection.execute(
        "INSERT INTO service_plans(asset_id, name, interval_days, last_done_at, active, "
        "created_at) VALUES (?, ?, 365, ?, ?, ?)",
        (asset_id, name, CREATED, active, CREATED),
    )


def seed_world(store: Store) -> None:
    """February 2026: POWER spends 100,000, TOOL 5,000, EMPTY nothing."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", south, power)
    saw = insert_asset(store, "SAW-1", north, tool)
    _plan(store, gen1, "Annual service")
    _plan(store, saw, "Blade check", active=0)

    _order(store, gen1, "annual SERVICE", "2026-02-03T09:00:00Z", "done", 30_000)
    _order(store, gen1, "Hydraulic leak", "2026-02-10T09:00:00Z", "done", 50_000)
    _order(store, gen1, "Hydraulic leak", "2026-02-20T09:00:00Z", "scheduled", 10_000)
    # No plan on GEN-2, so the same kind is corrective there.
    _order(store, gen2, "Annual service", "2026-02-05T09:00:00Z", "done", 20_000)
    _order(store, gen2, "Annual service", "2026-01-31T23:59:59Z", "done", 999)
    _order(store, gen2, "Annual service", "2026-03-01T00:00:00Z", "done", 888)
    _order(store, saw, "Blade check", "2026-02-07T09:00:00Z", "done", 5_000)
    _order(store, saw, "Motor", "2026-02-12T09:00:00Z", "in_progress", 7_000)
    _order(store, saw, "Motor", "2026-02-09T09:00:00Z", "cancelled", 4_000)


def category_row(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(row for row in report["categories"] if row["category_code"] == code)


def test_maintenance_budget_exact(store: Store) -> None:
    seed_world(store)
    report = maintenance_budget.maintenance_budget_report(
        store, BUDGETS, START, END, as_of=AS_OF, limit=2
    )
    assert report["window_days"] == 28.0
    assert report["elapsed_days"] == 14.0
    assert report["remaining_days"] == 14.0
    assert report["elapsed_percent"] == 50.0
    assert [row["category_code"] for row in report["categories"]] == ["POWER", "TOOL", "EMPTY"]

    power = category_row(report, "POWER")
    assert power["preventive"]["actual_cents"] == 30_000
    assert power["preventive"]["expected_cents"] == 25_000
    assert power["preventive"]["pace_variance_cents"] == -5_000
    assert power["preventive"]["pace_status"] == "over_pace"
    assert power["preventive"]["projected_cents"] == 60_000
    assert power["preventive"]["projected_status"] == "over"
    assert power["preventive"]["allowable_per_day_cents"] == 1428.57
    assert power["corrective"]["actual_cents"] == 70_000
    assert power["corrective"]["committed_cents"] == 10_000
    assert power["corrective"]["status"] == "over"
    assert power["corrective"]["utilisation_percent"] == 116.67
    assert power["corrective"]["remaining_after_committed_cents"] == -20_000
    assert power["corrective"]["allowable_per_day_cents"] == -1428.57
    assert power["total"] == {
        "budget_cents": 110_000,
        "actual_cents": 100_000,
        "committed_cents": 10_000,
        "variance_cents": 10_000,
        "remaining_after_committed_cents": 0,
        "over_budget": False,
        "over_by_cents": 0,
        "utilisation_percent": 90.91,
        "status": "at_risk",
        "expected_cents": 55_000,
        "pace_variance_cents": -45_000,
        "pace_status": "over_pace",
        "projected_cents": 200_000,
        "projected_variance_cents": -90_000,
        "projected_status": "over",
        "allowable_per_day_cents": 0.0,
    }
    assert power["orders"] == 3
    assert power["preventive_orders"] == 1
    assert power["corrective_orders"] == 2
    assert power["open_orders"] == 1
    assert power["average_order_cost_cents"] == 33333.33
    assert power["burn_rate_cents_per_day"] == 7142.86
    assert power["share_of_actual_percent"] == 95.24
    assert power["reasons"] == ["projected_over", "corrective_dominant"]

    tool = category_row(report, "TOOL")
    assert tool["preventive"]["budget_cents"] is None
    assert tool["preventive"]["actual_cents"] == 5_000
    assert tool["preventive"]["status"] == "no_budget"
    assert tool["corrective"]["actual_cents"] == 0
    assert tool["corrective"]["committed_cents"] == 7_000
    assert tool["total"]["budget_cents"] == 20_000
    assert tool["total"]["variance_cents"] == 15_000
    assert tool["total"]["utilisation_percent"] == 25.0
    assert tool["total"]["pace_status"] == "under_pace"
    assert tool["total"]["projected_cents"] == 10_000
    assert tool["total"]["remaining_after_committed_cents"] == 8_000
    assert tool["total"]["allowable_per_day_cents"] == 571.43
    assert tool["cancelled_orders"] == 1
    assert tool["share_of_actual_percent"] == 4.76
    assert tool["reasons"] == []

    empty = category_row(report, "EMPTY")
    assert empty["total"]["actual_cents"] == 0
    assert empty["share_of_actual_percent"] == 0.0
    assert empty["reasons"] == ["no_budget", "no_spend"]

    totals = report["totals"]
    assert totals["preventive"]["budget_cents"] == 50_000
    assert totals["preventive"]["budgeted_actual_cents"] == 30_000
    assert totals["preventive"]["actual_cents"] == 35_000
    assert totals["corrective"]["budget_cents"] == 60_000
    assert totals["corrective"]["budgeted_committed_cents"] == 10_000
    assert totals["corrective"]["committed_cents"] == 17_000
    assert totals["total"]["budget_cents"] == 130_000
    assert totals["total"]["budgeted_actual_cents"] == 105_000
    assert totals["total"]["actual_cents"] == 105_000
    assert totals["total"]["utilisation_percent"] == 80.77
    assert totals["total"]["projected_cents"] == 210_000
    assert totals["total"]["budgeted_categories"] == ["POWER", "TOOL"]

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["actual_cents"] == 85_000
    assert depots["NORTH"]["preventive_cents"] == 35_000
    assert depots["NORTH"]["committed_cents"] == 17_000
    assert depots["NORTH"]["share_of_actual_percent"] == 80.95
    assert depots["SOUTH"]["actual_cents"] == 20_000
    assert depots["SOUTH"]["corrective_cents"] == 20_000

    kinds = report["by_kind"]
    assert [(row["kind"], row["actual_cents"]) for row in kinds] == [
        ("annual SERVICE", 50_000),
        ("Hydraulic leak", 50_000),
        ("Blade check", 5_000),
        ("Motor", 0),
    ]
    assert kinds[0]["preventive_cents"] == 30_000
    assert kinds[0]["corrective_cents"] == 20_000
    assert kinds[3]["committed_cents"] == 7_000
    assert kinds[3]["cancelled_orders"] == 1

    assert [row["asset_code"] for row in report["top_assets"]] == ["GEN-1", "GEN-2"]
    assert report["top_assets"][0]["actual_cents"] == 80_000
    assert report["top_assets"][0]["share_of_actual_percent"] == 76.19
    assert report["over_budget_categories"] == []
    assert report["projected_over_categories"] == ["POWER"]
    assert report["at_risk_categories"] == ["POWER"]
    assert report["over_budget"] is False


def test_as_of_defaults_and_clamps(store: Store) -> None:
    seed_world(store)
    finished = maintenance_budget.maintenance_budget_report(store, BUDGETS, START, END)
    power = category_row(finished, "POWER")
    assert finished["elapsed_percent"] == 100.0
    assert power["total"]["expected_cents"] == 110_000
    assert power["total"]["projected_cents"] == 100_000
    assert power["total"]["allowable_per_day_cents"] is None

    early = maintenance_budget.maintenance_budget_report(
        store, BUDGETS, START, END, as_of="2026-01-15T00:00:00Z"
    )
    power = category_row(early, "POWER")
    assert early["elapsed_percent"] == 0.0
    assert power["total"]["expected_cents"] == 0
    assert power["total"]["projected_cents"] is None
    assert power["total"]["projected_status"] == "unknown"
    assert power["burn_rate_cents_per_day"] is None


def test_single_category_and_rows(store: Store) -> None:
    seed_world(store)
    single = maintenance_budget.category_maintenance_budget(
        store, BUDGETS, "TOOL", START, END, as_of=AS_OF
    )
    assert single["rank"] == 2
    assert single["total"]["actual_cents"] == 5_000
    with raises_code(NotFoundError, "category_not_found"):
        maintenance_budget.category_maintenance_budget(store, BUDGETS, "NOPE", START, END)

    report = maintenance_budget.maintenance_budget_report(store, BUDGETS, START, END, as_of=AS_OF)
    rows = maintenance_budget.maintenance_budget_rows(report)
    assert rows[0] == {
        "category_code": "POWER",
        "preventive_cents": 30_000,
        "corrective_cents": 70_000,
        "budget_cents": 110_000,
        "actual_cents": 100_000,
        "committed_cents": 10_000,
        "variance_cents": 10_000,
        "utilisation_percent": 90.91,
        "status": "at_risk",
        "expected_cents": 55_000,
        "pace_variance_cents": -45_000,
        "projected_cents": 200_000,
        "projected_status": "over",
        "orders": 3,
        "open_orders": 1,
    }
    with raises_code(ValidationError, "bad_report"):
        maintenance_budget.maintenance_budget_rows({"categories": "nope"})
    with raises_code(ValidationError, "bad_report"):
        maintenance_budget.maintenance_budget_rows({})


def test_empty_store_and_read_only(store: Store) -> None:
    report = maintenance_budget.maintenance_budget_report(store, {}, START, END)
    assert report["categories"] == []
    assert report["totals"]["total"]["budget_cents"] is None
    assert report["totals"]["total"]["actual_cents"] == 0

    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    maintenance_budget.maintenance_budget_report(store, BUDGETS, START, END, as_of=AS_OF)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]


def test_validate_budgets_normalises(store: Store) -> None:
    seed_world(store)
    checked = maintenance_budget.validate_budgets(
        store, {" POWER ": {"preventive_cents": 1, "corrective_cents": 2}, "TOOL": 3}
    )
    assert checked == {
        "POWER": {"preventive_cents": 1, "corrective_cents": 2, "total_cents": 3},
        "TOOL": {"preventive_cents": None, "corrective_cents": None, "total_cents": 3},
    }


@pytest.mark.parametrize(
    ("budgets", "code"),
    [
        ({"NOPE": 100}, "category_not_found"),
        ({"POWER": 100, " POWER ": 200}, "duplicate_category"),
        ({"POWER": {"fuel_cents": 100}}, "unknown_field"),
        ({"POWER": {1: 100}}, "unknown_field"),
        ({"POWER": {}}, "bad_budgets"),
        ({"POWER": -1}, "bad_money"),
        ({"POWER": True}, "bad_money"),
        ({"POWER": 10.5}, "bad_money"),
        ({"POWER": "100"}, "bad_money"),
        ({"POWER": {"preventive_cents": -5}}, "bad_money"),
        ([("POWER", 100)], "bad_budgets"),
        ({1: 100}, "bad_code"),
    ],
)
def test_bad_budgets_refused(store: Store, budgets: Any, code: str) -> None:
    seed_world(store)
    error = NotFoundError if code == "category_not_found" else ValidationError
    with raises_code(error, code):
        maintenance_budget.maintenance_budget_report(store, budgets, START, END)


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_bad_inputs_refused(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_money"):
        maintenance_budget.maintenance_budget_report(store, {"POWER": 10**5000}, START, END)
    with raises_code(ValidationError, "bad_window"):
        maintenance_budget.maintenance_budget_report(store, {}, END, START)
    with raises_code(ValidationError, "bad_window"):
        maintenance_budget.maintenance_budget_report(store, {}, START, START)
    with raises_code(ValidationError, "bad_window"):
        maintenance_budget.maintenance_budget_report(
            store, {}, "2026-01-01T00:00:00Z", "2037-01-01T00:00:00Z"
        )
    with raises_code(ValidationError, "bad_time"):
        maintenance_budget.maintenance_budget_report(store, {}, "2026-02-01T00:00:00.5Z", END)
    with raises_code(ValidationError, "bad_time"):
        maintenance_budget.maintenance_budget_report(store, {}, datetime(2026, 2, 1), END)
    with raises_code(ValidationError, "bad_time"):
        maintenance_budget.maintenance_budget_report(
            store, {}, datetime(2026, 2, 1, tzinfo=_Offsetless()), END
        )
    with raises_code(ValidationError, "bad_time"):
        maintenance_budget.maintenance_budget_report(
            store, {}, datetime(2026, 2, 1, microsecond=1, tzinfo=timezone.utc), END
        )
    for limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            maintenance_budget.maintenance_budget_report(store, {}, START, END, limit=limit)


def test_offset_text_normalised(store: Store) -> None:
    seed_world(store)
    report = maintenance_budget.maintenance_budget_report(
        store, BUDGETS, "2026-02-01T02:00:00+02:00", END, as_of=AS_OF
    )
    assert report["starts_at"] == START
    assert category_row(report, "POWER")["total"]["actual_cents"] == 100_000
