"""Damage analytics: exact cents across inspections, charges, claims."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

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
from kitward import damage_analytics
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"


def seed_world(store: Store) -> dict[str, int]:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    ids = {
        "GEN-1": insert_asset(store, "GEN-1", north, power),
        "GEN-2": insert_asset(store, "GEN-2", south, power),
        "SAW-1": insert_asset(store, "SAW-1", north, lift),
        "IDLE-1": insert_asset(store, "IDLE-1", south, lift),
        "CUST-1": insert_customer(store, "CUST-1"),
        "CUST-2": insert_customer(store, "CUST-2"),
    }
    rentals = [
        (1, "CUST-1", ["GEN-1", "SAW-1"], "2026-01-05T09:00:00Z", "2026-01-10T09:00:00Z"),
        (2, "CUST-1", ["GEN-1"], "2026-02-01T09:00:00Z", "2026-02-05T09:00:00Z"),
        (3, "CUST-2", ["GEN-2"], "2026-02-10T09:00:00Z", "2026-02-12T09:00:00Z"),
        (4, "CUST-2", ["SAW-1"], "2026-03-01T09:00:00Z", "2026-03-03T09:00:00Z"),
        (5, "CUST-1", ["GEN-2"], "2026-03-10T09:00:00Z", "2026-03-12T09:00:00Z"),
        (6, "CUST-2", [], "2026-03-14T09:00:00Z", "2026-03-15T09:00:00Z"),
    ]
    for rental_id, customer, assets, out, due in rentals:
        insert_returned_rental(
            store,
            rental_id,
            ids[customer],
            [ids[code] for code in assets],
            checked_out_at=out,
            due_at=due,
            deposit_held_cents=50000,
        )
    for rental_id, amount, at in [
        (1, 10001, "2026-01-10T10:00:00Z"),
        (1, -1001, "2026-01-20T10:00:00Z"),
        (2, 20000, "2026-02-05T10:00:00Z"),
        (3, 30000, "2026-02-12T10:00:00Z"),
        (5, 5000, "2026-03-12T10:00:00Z"),
        (6, 777, "2026-03-15T10:00:00Z"),
        (4, 999999, "2026-04-01T00:00:00Z"),  # at ends_at: excluded
    ]:
        insert_charge(store, rental_id, "damage", amount, at)
    insert_charge(store, 4, "cleaning", 4000, "2026-03-03T10:00:00Z")
    for asset, rental_id, result, damage, at in [
        ("GEN-1", 1, "fail", 25000, "2026-01-10T11:00:00Z"),
        ("SAW-1", 1, "pass", 3000, "2026-01-11T11:00:00Z"),
        ("GEN-1", 2, "pass", 0, "2026-02-06T11:00:00Z"),
        ("GEN-2", 3, "fail", 60000, "2026-02-12T11:00:00Z"),
        ("GEN-1", None, "fail", 5000, "2026-03-20T11:00:00Z"),
    ]:
        store.connection.execute(
            "INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (ids[asset], rental_id, result, damage, at),
        )
    for rental_id, asset, status, claimed, assessed, created, settled in [
        (2, "GEN-1", "settled", 25000, 20000, "2026-02-06T09:00:00Z", "2026-02-20T09:00:00Z"),
        (3, "GEN-2", "settled", 40000, 30000, "2026-02-13T09:00:00Z", "2026-03-15T09:00:00Z"),
        (1, "SAW-1", "open", 8000, None, "2026-01-12T09:00:00Z", None),
        (5, "GEN-2", "rejected", 6000, None, "2026-03-13T09:00:00Z", None),
    ]:
        store.connection.execute(
            "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
            "assessed_cents, created_at, settled_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (rental_id, ids[asset], status, claimed, assessed, created, settled),
        )
    return ids


def by_code(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {str(row[key]): row for row in rows}


def test_damage_report_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = damage_analytics.damage_report(store, START, END)
    assert audit_count(store) == before  # read-only

    totals = report["totals"]
    assert totals["inspections"] == 5
    assert totals["failed_inspections"] == 3
    assert totals["fail_percent"] == 60.0
    assert totals["inspection_damage_cents"] == 93000
    assert totals["charge_gross_cents"] == 65778
    assert totals["charge_credits_cents"] == 1001
    assert totals["charge_net_cents"] == 64777
    assert totals["claims"] == 4
    assert totals["claimed_cents"] == 79000
    assert totals["assessed_cents"] == 50000
    assert totals["assessed_percent"] == 76.92
    assert totals["settled_claims"] == 2
    assert totals["settled_recovery_cents"] == 50000
    assert totals["recovery_percent"] == 76.92
    assert totals["rentals_returned"] == 6
    assert totals["damaged_rentals"] == 5
    assert totals["incidence_percent"] == 83.33
    assert totals["asset_count"] == 4
    assert totals["assets_with_damage"] == 3
    assert totals["by_status"]["settled"] == {
        "count": 2,
        "claimed_cents": 65000,
        "assessed_cents": 50000,
    }
    assert totals["by_status"]["approved"]["count"] == 0
    assert totals["severity"] == [
        {"band": "minor", "event_count": 4, "amount_cents": 22000},
        {"band": "moderate", "event_count": 3, "amount_cents": 90000},
        {"band": "major", "event_count": 1, "amount_cents": 60000},
        {"band": "severe", "event_count": 0, "amount_cents": 0},
    ]
    assert totals["settlement_lag_days"] == {
        "count": 2,
        "average": 22.0,
        "median": 22.0,
        "minimum": 14.0,
        "maximum": 30.0,
    }

    assets = by_code(report["assets"], "asset_code")
    assert [row["asset_code"] for row in report["assets"]] == [
        "GEN-2",
        "GEN-1",
        "SAW-1",
        "IDLE-1",
    ]
    gen1 = assets["GEN-1"]
    assert gen1["rank"] == 2
    assert gen1["inspections"] == 3
    assert gen1["failed_inspections"] == 2
    assert gen1["inspection_damage_cents"] == 30000
    assert gen1["damage_events"] == 3
    assert gen1["charge_gross_cents"] == 25001  # 5,001 share + 20,000
    assert gen1["charge_credits_cents"] == 501
    assert gen1["charge_net_cents"] == 24500
    assert gen1["share_of_net_damage_percent"] == 37.82
    assert gen1["claims"] == 1
    assert gen1["settled_recovery_cents"] == 20000
    assert gen1["recovery_percent"] == 80.0
    assert gen1["rentals_returned"] == 2
    assert gen1["damaged_rentals"] == 2
    gen2 = assets["GEN-2"]
    assert gen2["charge_net_cents"] == 35000
    assert gen2["share_of_net_damage_percent"] == 54.03
    assert gen2["damage_events"] == 3
    assert gen2["claimed_cents"] == 46000
    assert assets["SAW-1"]["charge_net_cents"] == 4500
    assert assets["IDLE-1"]["charge_net_cents"] == 0
    assert assets["IDLE-1"]["fail_percent"] is None
    # Asset shares reconcile to the ledger minus the unattributed 777.
    assert sum(row["charge_net_cents"] for row in report["assets"]) == 64777 - 777

    categories = by_code(report["by_category"], "category_code")
    assert categories["POWER"]["charge_net_cents"] == 59500
    assert categories["POWER"]["inspection_damage_cents"] == 90000
    assert categories["POWER"]["recovery_percent"] == 76.92
    assert categories["LIFT"]["charge_net_cents"] == 4500
    depots = by_code(report["by_depot"], "depot_code")
    assert depots["NORTH"]["charge_net_cents"] == 29000
    assert depots["SOUTH"]["charge_net_cents"] == 35000

    customers = by_code(report["by_customer"], "customer_code")
    assert customers["CUST-1"]["charge_gross_cents"] == 35001
    assert customers["CUST-1"]["charge_net_cents"] == 34000
    assert customers["CUST-1"]["claimed_cents"] == 39000  # claims 1, 3 and 4
    assert customers["CUST-1"]["damaged_rentals"] == 3
    assert customers["CUST-1"]["rentals_returned"] == 3
    assert customers["CUST-2"]["charge_net_cents"] == 30777  # incl. unattributed
    assert customers["CUST-2"]["damaged_rentals"] == 2
    assert sum(row["charge_net_cents"] for row in report["by_customer"]) == 64777

    months = by_code(report["by_month"], "month")
    assert list(months) == ["2026-01", "2026-02", "2026-03"]
    assert months["2026-01"]["charge_net_cents"] == 9000
    assert months["2026-01"]["inspection_damage_cents"] == 28000
    assert months["2026-02"]["charge_net_cents"] == 50000
    assert months["2026-02"]["claimed_cents"] == 65000
    assert months["2026-03"]["charge_net_cents"] == 5777
    assert months["2026-03"]["rentals_returned"] == 3
    assert sum(row["charge_net_cents"] for row in report["by_month"]) == 64777

    assert [row["asset_code"] for row in report["repeat_assets"]] == [
        "GEN-2",
        "GEN-1",
        "SAW-1",
    ]
    assert [row["customer_code"] for row in report["repeat_customers"]] == [
        "CUST-1",
        "CUST-2",
    ]


def test_filters_and_limit(store: Store) -> None:
    seed_world(store)
    north = damage_analytics.damage_report(store, START, END, depot_code="NORTH")
    assert north["totals"]["charge_net_cents"] == 29000
    assert north["totals"]["claimed_cents"] == 33000
    assert north["totals"]["inspections"] == 4
    assert [row["asset_code"] for row in north["assets"]] == ["GEN-1", "SAW-1"]
    lift = damage_analytics.damage_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["charge_net_cents"] == 4500
    limited = damage_analytics.damage_report(store, START, END, limit=1)
    assert [row["asset_code"] for row in limited["assets"]] == ["GEN-2"]
    assert limited["totals"]["charge_net_cents"] == 64777


def test_single_asset_and_rows(store: Store) -> None:
    seed_world(store)
    entry = damage_analytics.asset_damage(store, "GEN-1", START, END)
    assert entry["rank"] == 2
    assert entry["charge_net_cents"] == 24500
    assert entry["starts_at"] == START
    with raises_code(NotFoundError, "asset_not_found"):
        damage_analytics.asset_damage(store, "NOPE-1", START, END)
    rows = damage_analytics.damage_rows(damage_analytics.damage_report(store, START, END))
    assert rows[0]["asset_code"] == "GEN-2"
    assert rows[0]["charge_net_cents"] == 35000
    with raises_code(ValidationError, "bad_report"):
        damage_analytics.damage_rows({"assets": "nope"})
    with raises_code(ValidationError, "bad_report"):
        damage_analytics.damage_rows({})


def test_offset_equivalence_and_empty(store: Store) -> None:
    seed_world(store)
    plain = damage_analytics.damage_report(store, START, END)
    offset = damage_analytics.damage_report(
        store, "2026-01-01T02:00:00+02:00", datetime(2026, 4, 1, tzinfo=UTC)
    )
    assert offset["totals"] == plain["totals"]
    empty = damage_analytics.damage_report(store, "2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z")
    assert empty["totals"]["charge_net_cents"] == 0
    assert empty["totals"]["incidence_percent"] is None
    assert empty["totals"]["recovery_percent"] is None
    assert empty["totals"]["settlement_lag_days"] is None
    assert [row["month"] for row in empty["by_month"]] == ["2027-01"]


def test_validation_matrix(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_window"):
        damage_analytics.damage_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        damage_analytics.damage_report(store, START, START)
    with raises_code(ValidationError, "bad_time"):
        damage_analytics.damage_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        damage_analytics.damage_report(store, datetime(2026, 1, 1), END)
    with raises_code(NotFoundError, "depot_not_found"):
        damage_analytics.damage_report(store, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        damage_analytics.damage_report(store, START, END, category_code="HEAVY")
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            damage_analytics.damage_report(store, START, END, limit=bad_limit)  # type: ignore[arg-type]
