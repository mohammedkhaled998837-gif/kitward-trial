"""Depot monthly budgets: exact spend, attribution and variance flags."""

from __future__ import annotations

from typing import Any

import pytest

from conftest import CREATED, insert_asset, insert_category, insert_depot, raises_code
from kitward import budget
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

BUDGETS: dict[str, Any] = {
    "NORTH": 100_000,
    "SOUTH": {"maintenance_cents": 10_000, "procurement_cents": 40_000},
}


def _maintenance(store: Store, asset_id: int, starts_at: str, status: str, cost_cents: int) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)",
        (asset_id, starts_at, "2026-03-02T00:00:00Z", status, cost_cents, CREATED),
    )


def _order(
    store: Store,
    vendor_id: int,
    category_id: int,
    *,
    status: str,
    ordered_at: str | None,
    quantity: int,
    received: int,
    unit_cost_cents: int,
) -> tuple[int, int]:
    cursor = store.connection.execute(
        "INSERT INTO purchase_orders(vendor_id, status, ordered_at, created_at) "
        "VALUES (?, ?, ?, ?)",
        (vendor_id, status, ordered_at, CREATED),
    )
    po_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO purchase_order_lines(po_id, category_id, description, quantity, "
        "unit_cost_cents, received_quantity) VALUES (?, ?, 'Generator', ?, ?, ?)",
        (po_id, category_id, quantity, unit_cost_cents, received),
    )
    return po_id, int(cursor.lastrowid or 0)


def _received_asset(
    store: Store, code: str, depot_id: int, category_id: int, po_id: int, line_id: int
) -> None:
    asset_id = insert_asset(store, code, depot_id, category_id)
    depot_code = "NORTH" if depot_id == 1 else "SOUTH"
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', 'asset.create', 'asset', ?, ?, ?)",
        (
            asset_id,
            f"{code} at {depot_code} from purchase order {po_id} line {line_id}",
            CREATED,
        ),
    )


def seed_world(store: Store) -> None:
    """February 2026 spend across NORTH, SOUTH and unbudgeted EAST.

    Maintenance done: NORTH 70,000, SOUTH 9,500, EAST 7,000.
    Procurement ordered in February: 92,000, of which 55,000 is
    attributed through received assets and 37,000 is unattributed.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    category = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, category)
    drill = insert_asset(store, "DRILL-1", south, category)
    saw = insert_asset(store, "SAW-1", east, category)

    _maintenance(store, gen, "2026-02-01T00:00:00Z", "done", 40_000)
    _maintenance(store, gen, "2026-02-20T09:00:00Z", "done", 30_000)
    _maintenance(store, gen, "2026-02-25T09:00:00Z", "scheduled", 10_000)
    _maintenance(store, gen, "2026-02-26T09:00:00Z", "in_progress", 5_000)
    _maintenance(store, gen, "2026-02-27T09:00:00Z", "cancelled", 999)
    _maintenance(store, gen, "2026-01-31T23:59:59Z", "done", 111)
    _maintenance(store, gen, "2026-03-01T00:00:00Z", "done", 222)
    _maintenance(store, drill, "2026-02-10T09:00:00Z", "done", 9_500)
    _maintenance(store, saw, "2026-02-10T09:00:00Z", "done", 7_000)

    cursor = store.connection.execute(
        "INSERT INTO vendors(code, name, created_at) VALUES ('ACME', 'Acme', ?)", (CREATED,)
    )
    vendor = int(cursor.lastrowid or 0)
    # Three ordered at 20,000; two received, one into each depot.
    po_id, line_id = _order(
        store,
        vendor,
        category,
        status="partially_received",
        ordered_at="2026-02-10T09:00:00Z",
        quantity=3,
        received=2,
        unit_cost_cents=20_000,
    )
    _received_asset(store, "NEW-1", north, category, po_id, line_id)
    _received_asset(store, "NEW-2", south, category, po_id, line_id)
    # One ordered and received into SOUTH.
    po_id, line_id = _order(
        store,
        vendor,
        category,
        status="received",
        ordered_at="2026-02-20T09:00:00Z",
        quantity=1,
        received=1,
        unit_cost_cents=15_000,
    )
    _received_asset(store, "NEW-3", south, category, po_id, line_id)
    # Ordered, nothing received yet: wholly unattributed.
    _order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at="2026-02-21T09:00:00Z",
        quantity=2,
        received=0,
        unit_cost_cents=5_000,
    )
    # Received on paper but no audit row names the asset: unattributed.
    _order(
        store,
        vendor,
        category,
        status="received",
        ordered_at="2026-02-22T09:00:00Z",
        quantity=1,
        received=1,
        unit_cost_cents=7_000,
    )
    # Draft, cancelled and other months never count.
    _order(
        store,
        vendor,
        category,
        status="draft",
        ordered_at=None,
        quantity=1,
        received=0,
        unit_cost_cents=99_000,
    )
    _order(
        store,
        vendor,
        category,
        status="cancelled",
        ordered_at="2026-02-15T09:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=88_000,
    )
    _order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at="2026-01-31T23:59:59Z",
        quantity=1,
        received=0,
        unit_cost_cents=77_000,
    )
    _order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at="2026-03-01T00:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=66_000,
    )


def depot_row(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(row for row in report["depots"] if row["depot_code"] == code)


def test_budget_report_exact_spend_and_variance(store: Store) -> None:
    seed_world(store)
    report = budget.budget_report(store, BUDGETS, 2026, 2)

    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert [row["depot_code"] for row in report["depots"]] == ["EAST", "NORTH", "SOUTH"]

    north = depot_row(report, "NORTH")
    assert north["maintenance"]["spend_cents"] == 70_000
    assert north["maintenance"]["budget_cents"] is None
    assert north["maintenance"]["status"] == "no_budget"
    assert north["procurement"]["spend_cents"] == 20_000
    assert north["total"] == {
        "budget_cents": 100_000,
        "spend_cents": 90_000,
        "variance_cents": 10_000,
        "over_budget": False,
        "over_by_cents": 0,
        "utilisation_percent": 90.0,
        "status": "at_risk",
    }
    assert north["maintenance_committed_cents"] == 15_000
    assert north["maintenance_orders"] == 2
    assert north["procurement_orders"] == 1

    south = depot_row(report, "SOUTH")
    assert south["maintenance"]["spend_cents"] == 9_500
    assert south["maintenance"]["variance_cents"] == 500
    assert south["maintenance"]["utilisation_percent"] == 95.0
    assert south["maintenance"]["status"] == "at_risk"
    assert south["procurement"]["spend_cents"] == 35_000
    assert south["procurement"]["status"] == "under"
    # Component budgets imply the total.
    assert south["total"]["budget_cents"] == 50_000
    assert south["total"]["spend_cents"] == 44_500
    assert south["total"]["variance_cents"] == 5_500
    assert south["total"]["utilisation_percent"] == 89.0
    assert south["total"]["status"] == "under"
    assert south["procurement_orders"] == 2

    east = depot_row(report, "EAST")
    assert east["depot_active"] is False
    assert east["total"]["budget_cents"] is None
    assert east["total"]["spend_cents"] == 7_000
    assert east["total"]["variance_cents"] is None
    assert east["total"]["utilisation_percent"] is None
    assert east["total"]["status"] == "no_budget"

    totals = report["totals"]
    assert totals["maintenance"]["budget_cents"] == 10_000
    assert totals["maintenance"]["budgeted_spend_cents"] == 9_500
    assert totals["maintenance"]["spend_cents"] == 86_500
    assert totals["procurement"]["budget_cents"] == 40_000
    assert totals["procurement"]["budgeted_spend_cents"] == 35_000
    assert totals["procurement"]["spend_cents"] == 55_000
    assert totals["total"]["budget_cents"] == 150_000
    assert totals["total"]["budgeted_spend_cents"] == 134_500
    assert totals["total"]["variance_cents"] == 15_500
    assert totals["total"]["spend_cents"] == 141_500
    assert totals["maintenance_committed_cents"] == 15_000
    assert totals["ordered_procurement_cents"] == 92_000
    assert totals["unattributed_procurement_cents"] == 37_000
    assert totals["grand_spend_cents"] == 178_500
    assert report["over_budget"] is False
    assert report["over_budget_depots"] == []
    assert report["at_risk_depots"] == ["NORTH"]


def test_over_budget_and_zero_budget_flags(store: Store) -> None:
    seed_world(store)
    report = budget.budget_report(store, {"NORTH": 80_000, "EAST": 0}, 2026, 2)
    north = depot_row(report, "NORTH")
    assert north["total"]["status"] == "over"
    assert north["total"]["over_budget"] is True
    assert north["total"]["over_by_cents"] == 10_000
    assert north["total"]["variance_cents"] == -10_000
    assert north["total"]["utilisation_percent"] == 112.5
    east = depot_row(report, "EAST")
    assert east["total"]["status"] == "over"
    assert east["total"]["utilisation_percent"] is None
    assert report["over_budget"] is True
    assert report["over_budget_depots"] == ["EAST", "NORTH"]


def test_explicit_total_need_not_match_components(store: Store) -> None:
    seed_world(store)
    budgets = {
        "SOUTH": {
            "maintenance_cents": 10_000,
            "procurement_cents": 40_000,
            "total_cents": 60_000,
        }
    }
    south = depot_row(budget.budget_report(store, budgets, 2026, 2), "SOUTH")
    assert south["total"]["budget_cents"] == 60_000
    assert south["total"]["variance_cents"] == 15_500


def test_empty_month_and_empty_store(store: Store) -> None:
    report = budget.budget_report(store, {}, 2026, 2)
    assert report["depots"] == []
    assert report["totals"]["total"]["budget_cents"] is None
    assert report["totals"]["grand_spend_cents"] == 0
    assert report["over_budget"] is False

    seed_world(store)
    april = budget.budget_report(store, BUDGETS, 2026, 4)
    assert april["totals"]["grand_spend_cents"] == 0
    assert depot_row(april, "NORTH")["total"]["status"] == "under"
    assert depot_row(april, "NORTH")["total"]["variance_cents"] == 100_000


def test_december_window_rolls_into_next_year(store: Store) -> None:
    seed_world(store)
    report = budget.budget_report(store, {}, 2026, 12)
    assert report["starts_at"] == "2026-12-01T00:00:00Z"
    assert report["ends_at"] == "2027-01-01T00:00:00Z"


def test_report_is_read_only(store: Store) -> None:
    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    budget.budget_report(store, BUDGETS, 2026, 2)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]


def test_validate_budgets_normalises(store: Store) -> None:
    seed_world(store)
    checked = budget.validate_budgets(
        store, {" NORTH ": 100_000, "SOUTH": {"maintenance_cents": 10_000}}
    )
    assert checked == {
        "NORTH": {
            "maintenance_cents": None,
            "procurement_cents": None,
            "total_cents": 100_000,
        },
        "SOUTH": {
            "maintenance_cents": 10_000,
            "procurement_cents": None,
            "total_cents": None,
        },
    }


@pytest.mark.parametrize(
    ("budgets", "code"),
    [
        ({"NOPE": 100}, "depot_not_found"),
        ({"NORTH": 100, " NORTH ": 200}, "duplicate_depot"),
        ({"NORTH": {"fuel_cents": 100}}, "unknown_field"),
        ({"NORTH": {}}, "bad_budgets"),
        ({"NORTH": -1}, "bad_money"),
        ({"NORTH": True}, "bad_money"),
        ({"NORTH": 10.5}, "bad_money"),
        ({"NORTH": "100"}, "bad_money"),
        ({"NORTH": 10**30}, "bad_money"),
        ({"NORTH": {"maintenance_cents": -5}}, "bad_money"),
    ],
)
def test_bad_budgets_refused(store: Store, budgets: dict[str, Any], code: str) -> None:
    seed_world(store)
    error = NotFoundError if code == "depot_not_found" else ValidationError
    with raises_code(error, code):
        budget.budget_report(store, budgets, 2026, 2)


@pytest.mark.parametrize(("year", "month"), [(2026, 0), (2026, 13), (1969, 2), (2026, True)])
def test_bad_month_refused(store: Store, year: Any, month: Any) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_int"):
        budget.budget_report(store, {}, year, month)


def test_budget_rows_flat(store: Store) -> None:
    seed_world(store)
    rows = budget.budget_rows(budget.budget_report(store, BUDGETS, 2026, 2))
    assert rows[1] == {
        "depot_code": "NORTH",
        "budget_cents": 100_000,
        "maintenance_spend_cents": 70_000,
        "procurement_spend_cents": 20_000,
        "spend_cents": 90_000,
        "variance_cents": 10_000,
        "utilisation_percent": 90.0,
        "status": "at_risk",
        "maintenance_committed_cents": 15_000,
    }
    with raises_code(ValidationError, "bad_report"):
        budget.budget_rows({"depots": "nope"})
    with raises_code(ValidationError, "bad_report"):
        budget.budget_rows({})
