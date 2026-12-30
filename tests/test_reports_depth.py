from __future__ import annotations

import pytest

from kitward.asset_reports import asset_roi
from kitward.errors import NotFoundError, ValidationError
from kitward.ledger_reports import customer_statement, receivables_aging
from kitward.reports import (
    customer_balances,
    depot_profit,
    revenue,
)
from kitward.store import Store

NOW = "2025-12-31T09:00:00Z"


def base(store: Store) -> None:
    """Two depots, three customers, three assets; no rentals yet."""
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO depots(id, code, name, created_at) VALUES (?, ?, ?, ?)",
            [(1, "NORTH", "North depot", NOW), (2, "SOUTH", "South depot", NOW)],
        )
        conn.executemany(
            "INSERT INTO customers(id, code, name, created_at) VALUES (?, ?, ?, ?)",
            [
                (1, "ACME", "Acme Builders", NOW),
                (2, "BETA", "Beta Events", NOW),
                (3, "GAMMA", "Gamma Hire", NOW),
            ],
        )
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) VALUES (1, 'TOOLS', 'Tools', ?)",
            (NOW,),
        )
        conn.executemany(
            "INSERT INTO assets(id, code, name, category_id, depot_id, "
            "daily_rate_cents, deposit_cents, replacement_cents, created_at) "
            "VALUES (?, ?, ?, 1, ?, 1000, 5000, ?, ?)",
            [
                (1, "DRILL-1", "Rotary drill", 1, 90000, NOW),
                (2, "SAW-1", "Circular saw", 2, 60000, NOW),
                (3, "GEN-1", "Generator", 1, 0, NOW),
            ],
        )


def add_rental(
    store: Store,
    rental_id: int,
    customer_id: int,
    asset_ids: list[int],
    *,
    checked_out_at: str = "2026-01-01T08:00:00Z",
    due_at: str = "2026-01-05T00:00:00Z",
    returned_at: str | None = None,
    deposit_held_cents: int = 0,
) -> None:
    status = "returned" if returned_at else "out"
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)",
            (rental_id, customer_id, checked_out_at, due_at, NOW),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 1000, 5000)",
            [(rental_id, asset_id) for asset_id in asset_ids],
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rental_id,
                rental_id,
                checked_out_at,
                due_at,
                returned_at,
                status,
                deposit_held_cents,
                NOW,
            ),
        )


def add_charge(
    store: Store, charge_id: int, rental_id: int, kind: str, amount: int, at: str
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO charges(id, rental_id, kind, amount_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (charge_id, rental_id, kind, amount, at),
        )


def add_payment(
    store: Store,
    payment_id: int,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount: int,
    at: str,
    note: str = "",
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO payments(id, customer_id, rental_id, kind, amount_cents, "
            "note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (payment_id, customer_id, rental_id, kind, amount, note, at),
        )


def test_receivables_aging_buckets_and_allocation(store: Store) -> None:
    base(store)
    # ACME rentals across every bucket as of 2026-04-01T00:00:00Z.
    add_rental(store, 1, 1, [1], due_at="2026-04-02T00:00:00Z")  # not due
    add_rental(store, 2, 1, [1], due_at="2026-03-02T00:00:00Z")  # exactly 30d
    add_rental(store, 3, 1, [1], due_at="2026-03-01T00:00:00Z")  # 31d
    add_rental(store, 4, 1, [1], due_at="2026-01-30T00:00:00Z")  # 61d
    add_rental(
        store,
        5,
        1,
        [1],
        checked_out_at="2025-12-27T08:00:00Z",
        due_at="2025-12-31T00:00:00Z",
    )  # 91d
    add_charge(store, 1, 1, "rental", 10000, "2026-03-30T00:00:00Z")
    add_charge(store, 2, 2, "rental", 5000, "2026-02-25T00:00:00Z")
    add_charge(store, 3, 3, "rental", 7000, "2026-02-24T00:00:00Z")
    add_charge(store, 4, 4, "rental", 3000, "2026-01-25T00:00:00Z")
    add_charge(store, 5, 5, "rental", 2000, "2025-12-27T00:00:00Z")
    add_payment(store, 1, 1, 1, "payment", 4000, "2026-03-30T01:00:00Z")
    add_payment(store, 2, 1, 3, "payment", 1000, "2026-02-26T00:00:00Z")
    # Unallocated settlement clears the oldest debt first, so it comes off
    # the current rental only after every older bucket is fully carried.
    add_payment(store, 3, 1, None, "payment", 1500, "2026-03-31T00:00:00Z")
    # BETA is in credit and must be omitted.
    add_rental(store, 6, 2, [2], due_at="2026-03-15T00:00:00Z")
    add_charge(store, 6, 6, "rental", 1000, "2026-03-10T00:00:00Z")
    add_payment(store, 4, 2, 6, "payment", 3000, "2026-03-11T00:00:00Z")
    # GAMMA owes only because of an unallocated refund: no due date, current.
    add_rental(store, 7, 3, [2], due_at="2026-02-01T00:00:00Z")
    add_charge(store, 7, 7, "rental", 1000, "2026-01-28T00:00:00Z")
    add_payment(store, 5, 3, 7, "payment", 1000, "2026-01-29T00:00:00Z")
    add_payment(store, 6, 3, None, "refund", 700, "2026-02-02T00:00:00Z", "goodwill")

    report = receivables_aging(store, "2026-04-01T00:00:00Z")
    assert report["as_of"] == "2026-04-01T00:00:00Z"
    assert [row["customer_code"] for row in report["customers"]] == ["ACME", "GAMMA"]
    acme, gamma = report["customers"]
    assert acme["balance_cents"] == 20500
    assert acme["current_cents"] == 4500
    assert acme["days_1_30_cents"] == 5000
    assert acme["days_31_60_cents"] == 6000
    assert acme["days_61_90_cents"] == 3000
    assert acme["days_over_90_cents"] == 2000
    assert acme["oldest_due_at"] == "2025-12-31T00:00:00Z"
    assert gamma["balance_cents"] == 700
    assert gamma["current_cents"] == 700
    assert gamma["oldest_due_at"] is None
    assert report["totals"] == {
        "balance_cents": 21200,
        "current_cents": 5200,
        "days_1_30_cents": 5000,
        "days_31_60_cents": 6000,
        "days_61_90_cents": 3000,
        "days_over_90_cents": 2000,
    }


def test_receivables_aging_empty_and_bad_instant(store: Store) -> None:
    base(store)
    report = receivables_aging(store, "2026-04-01T00:00:00Z")
    assert report["customers"] == []
    assert report["totals"]["balance_cents"] == 0
    with pytest.raises(ValidationError):
        receivables_aging(store, "2026-04-01T00:00:00")  # naive, no offset


def test_depot_profit_reconciles_with_revenue(store: Store) -> None:
    base(store)
    add_rental(store, 1, 1, [1, 2])  # DRILL-1 NORTH + SAW-1 SOUTH
    add_rental(store, 2, 2, [3])  # GEN-1 NORTH
    add_charge(store, 1, 1, "rental", 100001, "2026-01-02T00:00:00Z")
    add_charge(store, 2, 1, "delivery", 2000, "2026-01-02T01:00:00Z")
    add_charge(store, 3, 1, "delivery", -501, "2026-01-03T00:00:00Z")
    add_charge(store, 4, 2, "rental", 30000, "2026-01-04T00:00:00Z")
    add_charge(store, 5, 2, "delivery", -1000, "2026-01-05T00:00:00Z")
    add_charge(store, 6, 2, "rental", 8888, "2026-02-01T00:00:00Z")  # outside
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, "
            "ends_at, status, cost_cents, created_at) "
            "VALUES (?, ?, 'service', ?, ?, ?, ?, ?)",
            [
                (1, 1, "2026-01-12T09:00:00Z", "2026-01-12T17:00:00Z", "done", 7500, NOW),
                (2, 2, "2026-01-20T09:00:00Z", "2026-01-20T17:00:00Z", "done", 1200, NOW),
                (3, 2, "2026-01-21T09:00:00Z", "2026-01-21T17:00:00Z", "scheduled", 9999, NOW),
                (4, 2, "2026-02-02T09:00:00Z", "2026-02-02T17:00:00Z", "done", 2000, NOW),
            ],
        )

    report = depot_profit(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    north, south = report["depots"]
    assert north == {
        "depot_code": "NORTH",
        "gross_revenue_cents": 81001,
        "delivery_reversals_cents": 1251,
        "delivery_fees_net_cents": -251,
        "revenue_cents": 79750,
        "maintenance_cost_cents": 7500,
        "profit_cents": 72250,
    }
    assert south == {
        "depot_code": "SOUTH",
        "gross_revenue_cents": 51000,
        "delivery_reversals_cents": 250,
        "delivery_fees_net_cents": 750,
        "revenue_cents": 50750,
        "maintenance_cost_cents": 1200,
        "profit_cents": 49550,
    }
    assert report["totals"]["revenue_cents"] == 130500
    assert report["totals"]["profit_cents"] == 121800
    # Revenue per depot matches the revenue report for the same window.
    by_depot = {
        row["depot_code"]: row["total_cents"]
        for row in revenue(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")["by_depot"]
    }
    assert by_depot == {"NORTH": 79750, "SOUTH": 50750}


def test_customer_statement_running_balance_and_custody(store: Store) -> None:
    base(store)
    add_rental(store, 1, 1, [1], deposit_held_cents=50000)
    add_charge(store, 1, 1, "rental", 100000, "2026-01-02T00:00:00Z")
    add_charge(store, 2, 1, "late", 999, "2026-01-03T00:00:00Z")
    add_payment(store, 1, 1, 1, "deposit", 50000, "2026-01-01T08:00:00Z")
    add_payment(store, 2, 1, 1, "payment", 40000, "2026-01-02T01:00:00Z")
    add_payment(store, 3, 1, 1, "writeoff", 2332, "2026-01-03T01:00:00Z")
    add_payment(store, 4, 1, 1, "refund", 1000, "2026-01-03T02:00:00Z", "goodwill")
    add_payment(
        store,
        5,
        1,
        1,
        "refund",
        5000,
        "2026-01-04T00:00:00Z",
        "deposit refund partial",
    )
    add_payment(store, 6, 1, None, "payment", 500, "2026-01-05T00:00:00Z")

    statement = customer_statement(store, "ACME")
    lines = statement["lines"]
    assert [line["kind"] for line in lines] == [
        "deposit_held",
        "rental",
        "payment",
        "late",
        "writeoff",
        "refund",
        "deposit_refund",
        "payment",
    ]
    assert [line["running_balance_cents"] for line in lines] == [
        0,
        100000,
        60000,
        60999,
        58667,
        59667,
        59667,
        59167,
    ]
    assert [line["custody_held_cents"] for line in lines] == [
        50000,
        50000,
        50000,
        50000,
        50000,
        50000,
        45000,
        45000,
    ]
    assert lines[0]["amount_cents"] == 50000
    assert lines[0]["balance_effect_cents"] == 0
    assert lines[5]["amount_cents"] == -1000
    assert lines[5]["balance_effect_cents"] == 1000
    assert lines[7]["rental_id"] is None
    assert statement["opening_balance_cents"] == 0
    assert statement["closing_balance_cents"] == 59167
    assert statement["closing_custody_held_cents"] == 45000
    balances = {row["customer_code"]: row for row in customer_balances(store)}
    assert balances["ACME"]["balance_cents"] == statement["closing_balance_cents"]
    assert balances["ACME"]["deposit_held_cents"] == 45000

    windowed = customer_statement(store, "ACME", starts_at="2026-01-03T00:00:00Z")
    assert windowed["opening_balance_cents"] == 60000
    assert windowed["opening_custody_held_cents"] == 50000
    assert [line["kind"] for line in windowed["lines"]] == [
        "late",
        "writeoff",
        "refund",
        "deposit_refund",
        "payment",
    ]
    assert windowed["closing_balance_cents"] == 59167

    ended = customer_statement(store, "ACME", ends_at="2026-01-03T00:00:00Z")
    assert [line["kind"] for line in ended["lines"]] == [
        "deposit_held",
        "rental",
        "payment",
    ]
    assert ended["closing_balance_cents"] == 60000
    assert ended["closing_custody_held_cents"] == 50000

    empty = customer_statement(store, "BETA")
    assert empty["lines"] == []
    assert empty["closing_balance_cents"] == 0
    with pytest.raises(NotFoundError):
        customer_statement(store, "NOPE")
    with pytest.raises(ValidationError):
        customer_statement(
            store,
            "ACME",
            starts_at="2026-01-03T00:00:00Z",
            ends_at="2026-01-03T00:00:00Z",
        )


def test_asset_roi_split_costs_and_payback(store: Store) -> None:
    base(store)
    add_rental(store, 1, 1, [1, 2])  # DRILL-1 + SAW-1, out, due Jan 5
    add_rental(
        store,
        2,
        1,
        [1],
        checked_out_at="2026-01-10T08:00:00Z",
        due_at="2026-01-12T08:00:00Z",
        returned_at="2026-01-12T08:00:00Z",
    )
    add_charge(store, 1, 1, "rental", 100001, "2026-01-02T00:00:00Z")
    add_charge(store, 2, 1, "late", 999, "2026-01-06T00:00:00Z")
    add_charge(store, 3, 1, "damage", -101, "2026-01-06T01:00:00Z")
    add_charge(store, 4, 1, "cleaning", 777, "2026-01-06T02:00:00Z")
    add_charge(store, 5, 1, "delivery", 2000, "2026-01-01T09:00:00Z")
    add_charge(store, 6, 2, "rental", 10000, "2026-01-10T09:00:00Z")
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, "
            "ends_at, status, cost_cents, created_at) "
            "VALUES (?, 1, 'service', ?, ?, ?, ?, ?)",
            [
                (1, "2026-01-20T09:00:00Z", "2026-01-20T17:00:00Z", "done", 7500, NOW),
                (2, "2026-02-20T09:00:00Z", "2026-02-20T17:00:00Z", "done", 500, NOW),
                (3, "2026-03-20T09:00:00Z", "2026-03-20T17:00:00Z", "scheduled", 9999, NOW),
            ],
        )

    roi = asset_roi(store, "DRILL-1")
    # Remainder cents go to DRILL-1, first line by asset code.
    assert roi["rental_revenue_cents"] == 60001
    assert roi["late_revenue_cents"] == 500
    assert roi["damage_revenue_cents"] == -51
    assert roi["revenue_cents"] == 60450
    assert roi["maintenance_cost_cents"] == 8000
    assert roi["maintenance_orders"] == 2
    assert roi["net_cents"] == 52450
    assert roi["rental_count"] == 2
    assert roi["rented_seconds"] == 489600
    assert roi["rented_days"] == 5.67
    assert roi["replacement_cents"] == 90000
    assert roi["payback_percent"] == 58.28
    assert roi["depot_code"] == "NORTH"

    idle = asset_roi(store, "GEN-1")
    assert idle["revenue_cents"] == 0
    assert idle["rental_count"] == 0
    assert idle["rented_days"] == 0.0
    assert idle["payback_percent"] is None  # replacement cost is zero

    with pytest.raises(NotFoundError):
        asset_roi(store, "NOPE-1")
