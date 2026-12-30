"""Cost structure: exact component shares and reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_purchase_order,
    insert_returned_rental,
    insert_vendor,
    raises_code,
)
from kitward import cost_structure
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc  # datetime.UTC is 3.11+; the alias is the same object
FEB = "2026-02-01T00:00:00Z"
MAR = "2026-03-01T00:00:00Z"


def _maintenance(
    store: Store, asset_id: int, kind: str, starts: str, status: str, cost: int
) -> None:

    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (asset_id, kind, starts, "2026-02-28T00:00:00Z", status, cost, FEB),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    acme = insert_customer(store, "ACME")
    insert_returned_rental(
        store,
        1,
        acme,
        [gen],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-12T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        2,
        acme,
        [saw],
        checked_out_at="2026-02-03T09:00:00Z",
        due_at="2026-02-08T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 1, "rental", 100000, "2026-02-02T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-12T09:00:00Z")
    insert_charge(store, 2, "rental", 50000, "2026-02-03T09:00:00Z")
    insert_charge(store, 1, "rental", 777, "2026-01-15T09:00:00Z")
    _maintenance(store, gen, "service", "2026-02-05T09:00:00Z", "done", 20000)
    _maintenance(store, gen, "repair", "2026-02-20T09:00:00Z", "done", 10000)
    _maintenance(store, saw, "service", "2026-02-10T09:00:00Z", "done", 5000)
    _maintenance(store, gen, "service", "2026-02-25T09:00:00Z", "scheduled", 7000)
    _maintenance(store, gen, "repair", "2026-02-26T09:00:00Z", "cancelled", 999)
    _maintenance(store, gen, "service", "2026-01-05T09:00:00Z", "done", 1111)
    insert_payment(store, acme, 1, "writeoff", 8000, "2026-02-15T09:00:00Z")
    insert_payment(store, acme, 1, "writeoff", 2222, "2026-01-15T09:00:00Z")
    vendor = insert_vendor(store, "VEND", "Vendor")
    insert_purchase_order(
        store,
        vendor,
        power,
        status="placed",
        ordered_at="2026-02-06T09:00:00Z",
        quantity=2,
        received=1,
        unit_cost_cents=30000,
    )
    insert_purchase_order(
        store,
        vendor,
        power,
        status="draft",
        ordered_at="2026-02-06T09:00:00Z",
        quantity=9,
        received=0,
        unit_cost_cents=99999,
    )


def test_cost_structure_exact(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log", ())
    report = cost_structure.cost_structure_report(store, FEB, MAR)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log", ())
    assert before == after  # read-only

    assert report["band"] == "moderate"
    assert report["flags"] == [
        "maintenance_dominant",
        "writeoffs_present",
        "procurement_exceeds_cost",
    ]
    totals = report["totals"]
    assert totals["gross_billed_revenue_cents"] == 150000
    assert totals["credits_cents"] == 5000
    assert totals["net_revenue_cents"] == 145000
    assert totals["maintenance_cents"] == 35000
    assert totals["writeoff_cents"] == 8000
    assert totals["total_cost_cents"] == 48000
    assert totals["operating_profit_cents"] == 102000
    assert totals["cost_percent_of_net_revenue"] == 33.1
    assert totals["cost_percent_of_gross_revenue"] == 32.0
    assert totals["component_hhi"] == 5703.13
    assert totals["largest_component"] == "maintenance"
    assert totals["largest_component_share_percent"] == 72.92

    components = {entry["component"]: entry for entry in report["components"]}
    assert [entry["component"] for entry in report["components"]] == [
        "maintenance",
        "writeoffs",
        "credits",
    ]
    assert components["maintenance"]["count"] == 3
    assert components["maintenance"]["average_cents"] == 11666.67
    assert components["maintenance"]["percent_of_net_revenue"] == 24.14
    assert components["writeoffs"]["share_of_total_cost_percent"] == 16.67
    assert components["credits"]["share_of_total_cost_percent"] == 10.42
    assert components["credits"]["percent_of_gross_revenue"] == 3.33

    depots = {entry["depot_code"]: entry for entry in report["by_depot"]}
    assert depots["NORTH"]["maintenance_cents"] == 30000
    assert depots["SOUTH"]["maintenance_cents"] == 5000
    assert depots["EAST"]["total_cost_cents"] == 0
    assert depots["unattributed"]["total_cost_cents"] == 13000
    assert sum(e["total_cost_cents"] for e in report["by_depot"]) == 48000
    categories = {e["category_code"]: e for e in report["by_category"]}
    assert categories["POWER"]["maintenance_cents"] == 30000
    assert categories["TOOL"]["maintenance_cents"] == 5000
    assert categories["EMPTY"]["total_cost_cents"] == 0
    assert sum(e["total_cost_cents"] for e in report["by_category"]) == 48000

    kinds = {(e["source"], e["kind"]): e for e in report["by_kind"]}
    assert kinds[("maintenance", "service")]["amount_cents"] == 25000
    assert kinds[("maintenance", "service")]["count"] == 2
    assert kinds[("maintenance", "repair")]["amount_cents"] == 10000
    assert kinds[("credits", "damage")]["amount_cents"] == 5000
    assert sum(e["amount_cents"] for e in report["by_kind"]) == 40000

    assert report["by_month"] == [
        {
            "month": "2026-02",
            "maintenance_cents": 35000,
            "writeoff_cents": 8000,
            "credits_cents": 5000,
            "total_cost_cents": 48000,
            "share_of_total_cost_percent": 100.0,
        }
    ]

    assets = report["assets"]
    assert [entry["asset_code"] for entry in assets] == ["GEN-1", "SAW-1"]
    assert assets[0]["maintenance_cents"] == 30000
    assert assets[0]["orders"] == 2
    assert assets[0]["average_order_cents"] == 15000.0
    assert assets[0]["share_of_maintenance_percent"] == 85.71
    assert report["assets_total"] == 2

    memo = report["memo"]
    assert memo["committed_maintenance_cents"] == 7000
    assert memo["committed_maintenance_orders"] == 1
    assert memo["cancelled_maintenance_orders"] == 1
    assert memo["procurement_ordered_cents"] == 60000
    assert memo["procurement_received_cents"] == 30000
    assert memo["procurement_unreceived_cents"] == 30000
    assert memo["procurement_orders"] == 1


def test_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    limited = cost_structure.cost_structure_report(store, FEB, MAR, limit=1)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["GEN-1"]
    assert limited["assets_total"] == 2
    assert limited["totals"]["total_cost_cents"] == 48000

    single = cost_structure.depot_cost_structure(store, "NORTH", FEB, MAR)
    assert single["depot"]["maintenance_cents"] == 30000
    assert single["totals"]["total_cost_cents"] == 48000
    with raises_code(NotFoundError, "depot_not_found"):
        cost_structure.depot_cost_structure(store, "WEST", FEB, MAR)

    rows = cost_structure.cost_structure_rows(limited)
    assert [row["component"] for row in rows] == ["maintenance", "writeoffs", "credits"]
    assert sum(int(row["amount_cents"]) for row in rows) == 48000
    with raises_code(ValidationError, "bad_report"):
        cost_structure.cost_structure_rows({"components": [{"nope": 1}]})
    with raises_code(ValidationError, "bad_report"):
        cost_structure.cost_structure_rows({})


def test_empty_and_offset_equivalence(store: Store) -> None:
    empty = cost_structure.cost_structure_report(store, FEB, MAR)
    assert empty["band"] == "unrated"
    assert empty["flags"] == ["no_recorded_cost"]
    assert empty["totals"]["total_cost_cents"] == 0
    assert empty["totals"]["component_hhi"] is None
    assert empty["totals"]["largest_component"] is None
    assert empty["by_month"][0]["share_of_total_cost_percent"] is None

    _seed(store)
    plain = cost_structure.cost_structure_report(store, FEB, MAR)
    offset = cost_structure.cost_structure_report(
        store, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert offset == plain
    aware = cost_structure.cost_structure_report(
        store,
        datetime(2026, 2, 1, tzinfo=UTC),
        datetime(2026, 3, 1, tzinfo=UTC),
    )
    assert aware == plain


def test_validation(store: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        cost_structure.cost_structure_report(store, MAR, FEB)
    with raises_code(ValidationError, "bad_window"):
        cost_structure.cost_structure_report(store, FEB, FEB)
    with raises_code(ValidationError, "bad_time"):
        cost_structure.cost_structure_report(store, "2026-02-01T00:00:00.5Z", MAR)
    with raises_code(ValidationError, "bad_time"):
        cost_structure.cost_structure_report(store, datetime(2026, 2, 1), MAR)

    class OffsetLess(datetime):
        def utcoffset(self) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        cost_structure.cost_structure_report(
            store, OffsetLess(2026, 2, 1, tzinfo=timezone.utc), MAR
        )
    for bad_limit in (0, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            cost_structure.cost_structure_report(store, FEB, MAR, limit=bad_limit)
    with raises_code(ValidationError, "bad_int"):
        cost_structure.cost_structure_report(store, FEB, MAR, limit=10**5000)


@pytest.mark.parametrize(
    ("maintenance", "expected"),
    [(10000, "lean"), (30000, "moderate"), (60000, "heavy"), (90000, "critical")],
)
def test_bands(store: Store, maintenance: int, expected: str) -> None:
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", depot, power)
    acme = insert_customer(store, "ACME")
    insert_returned_rental(
        store,
        1,
        acme,
        [gen],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-12T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 1, "rental", 100000, "2026-02-02T09:00:00Z")
    _maintenance(store, gen, "service", "2026-02-05T09:00:00Z", "done", maintenance)
    report = cost_structure.cost_structure_report(store, FEB, MAR)
    assert report["band"] == expected
