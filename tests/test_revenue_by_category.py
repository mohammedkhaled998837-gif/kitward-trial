"""Revenue by category/depot/month: exact splits and reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.reports import revenue
from kitward.revenue_by_category import (
    category_revenue,
    revenue_breakdown,
    revenue_rows,
)
from kitward.store import Store

UTC = timezone.utc  # datetime.UTC is 3.11+; the alias is the same object

START = "2026-01-15T00:00:00Z"
END = "2026-03-15T00:00:00Z"


def _rental(store: Store, customer_id: int, asset_ids: list[int]) -> int:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10000) for asset_id in asset_ids],
        starts_at="2026-01-01T09:00:00Z",
        ends_at="2026-01-03T09:00:00Z",
        status="fulfilled",
        quoted_cents=20000,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (
            reservation_id,
            "2026-01-01T09:00:00Z",
            "2026-01-03T09:00:00Z",
            "2026-01-03T09:00:00Z",
            "2026-01-01T09:00:00Z",
        ),
    )
    return int(cursor.lastrowid or 0)


def _charge(store: Store, rental_id: int, kind: str, cents: int, created_at: str) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
        (rental_id, kind, cents, created_at),
    )


def seed_world(store: Store) -> None:
    """Jan-Mar 2026 world; every expected cent below is hand-computed.

    R1 GEN-1 (POWER/NORTH) + LIFT-2 (LIFT/SOUTH): rental 10,001 in Feb
    splits 5,001/5,000 (remainder to the NORTH line), damage credit
    -1,001 splits -501/-500. R2 GEN-2 (POWER/SOUTH): rental 20,000 in
    Jan, cleaning 0 and late 3,000 in Feb/Mar. R3 GEN-1+GEN-2+LIFT-1:
    delivery 9,000 in Feb, 3,000 per line. R4 has no lines: other 777
    unattributed. Two charges sit outside the window.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", south, power)
    lift1 = insert_asset(store, "LIFT-1", north, lift)
    lift2 = insert_asset(store, "LIFT-2", south, lift)

    r1 = _rental(store, customer, [gen1, lift2])
    _charge(store, r1, "rental", 10001, "2026-02-01T09:00:00Z")
    _charge(store, r1, "damage", -1001, "2026-02-10T09:00:00Z")
    r2 = _rental(store, customer, [gen2])
    _charge(store, r2, "rental", 20000, "2026-01-20T09:00:00Z")
    _charge(store, r2, "cleaning", 0, "2026-02-05T09:00:00Z")
    _charge(store, r2, "late", 3000, "2026-03-01T09:00:00Z")
    _charge(store, r2, "rental", 99999, "2026-01-14T09:00:00Z")
    _charge(store, r2, "rental", 88888, "2026-03-15T00:00:00Z")
    r3 = _rental(store, customer, [gen1, gen2, lift1])
    _charge(store, r3, "delivery", 9000, "2026-02-15T09:00:00Z")
    r4 = _rental(store, customer, [])
    _charge(store, r4, "other", 777, "2026-02-20T09:00:00Z")
    store.connection.commit()


def test_breakdown_exact_and_reconciles(store: Store) -> None:
    seed_world(store)
    report = revenue_breakdown(store, START, END)

    assert report["starts_at"] == START
    assert report["ends_at"] == END
    totals = report["totals"]
    assert totals["total_cents"] == 41777
    assert totals["gross_cents"] == 42778
    assert totals["credits_cents"] == 1001
    assert totals["charge_count"] == 7
    assert totals["rental_count"] == 4
    assert totals["unattributed_cents"] == 777
    assert totals["category_count"] == 3
    assert totals["depot_count"] == 3
    assert totals["month_count"] == 3

    categories = {row["category_code"]: row for row in report["by_category"]}
    assert [row["category_code"] for row in report["by_category"]] == [
        "POWER",
        "LIFT",
        "unattributed",
        "EMPTY",
    ]
    power = categories["POWER"]
    assert power["rank"] == 1
    assert power["total_cents"] == 33500
    assert power["gross_cents"] == 34001
    assert power["credits_cents"] == 501
    assert power["charge_count"] == 6
    assert power["rental_count"] == 3
    assert power["share_percent"] == 80.19
    lift = categories["LIFT"]
    assert lift["total_cents"] == 7500
    assert lift["gross_cents"] == 8000
    assert lift["credits_cents"] == 500
    assert lift["charge_count"] == 3
    assert lift["rental_count"] == 2
    assert lift["share_percent"] == 17.95
    assert categories["EMPTY"]["total_cents"] == 0
    assert categories["EMPTY"]["share_percent"] == 0.0
    assert categories["unattributed"]["name"] == "Unattributed"

    # Remainder cents land on the first line (NORTH before SOUTH).
    power_depots = {row["depot_code"]: row["total_cents"] for row in power["by_depot"]}
    assert power_depots == {"NORTH": 7500, "SOUTH": 26000, "EAST": 0, "unattributed": 0}
    power_kinds = {row["kind"]: row["total_cents"] for row in power["by_kind"]}
    assert power_kinds == {
        "rental": 25001,
        "late": 3000,
        "damage": -501,
        "cleaning": 0,
        "delivery": 6000,
        "other": 0,
    }
    power_months = {row["month"]: row["total_cents"] for row in power["by_month"]}
    assert power_months == {"2026-01": 20000, "2026-02": 10500, "2026-03": 3000}

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert [row["depot_code"] for row in report["by_depot"]] == [
        "SOUTH",
        "NORTH",
        "unattributed",
        "EAST",
    ]
    assert depots["SOUTH"]["total_cents"] == 30500
    assert depots["SOUTH"]["charge_count"] == 6
    assert depots["NORTH"]["total_cents"] == 10500
    assert depots["NORTH"]["charge_count"] == 3
    assert depots["EAST"]["total_cents"] == 0
    assert depots["EAST"]["active"] is False
    assert depots["unattributed"]["active"] is None

    months = report["by_month"]
    assert [row["month"] for row in months] == ["2026-01", "2026-02", "2026-03"]
    assert [row["total_cents"] for row in months] == [20000, 18777, 3000]
    assert [row["charge_count"] for row in months] == [1, 5, 1]
    assert months[0]["starts_at"] == START
    assert months[0]["ends_at"] == "2026-02-01T00:00:00Z"
    assert months[2]["starts_at"] == "2026-03-01T00:00:00Z"
    assert months[2]["ends_at"] == END
    feb_categories = {row["category_code"]: row["total_cents"] for row in months[1]["by_category"]}
    assert feb_categories == {"POWER": 10500, "LIFT": 7500, "EMPTY": 0, "unattributed": 777}

    kinds = {row["kind"]: row for row in report["by_kind"]}
    assert [row["kind"] for row in report["by_kind"]] == [
        "rental",
        "late",
        "damage",
        "cleaning",
        "delivery",
        "other",
    ]
    assert kinds["rental"]["total_cents"] == 30001
    assert kinds["damage"]["total_cents"] == -1001
    assert kinds["damage"]["credits_cents"] == 1001
    assert kinds["cleaning"]["charge_count"] == 1

    cells = {
        (row["category_code"], row["depot_code"], row["month"]): row["total_cents"]
        for row in report["cells"]
    }
    assert cells == {
        ("LIFT", "NORTH", "2026-02"): 3000,
        ("LIFT", "SOUTH", "2026-02"): 4500,
        ("POWER", "NORTH", "2026-02"): 7500,
        ("POWER", "SOUTH", "2026-01"): 20000,
        ("POWER", "SOUTH", "2026-02"): 3000,
        ("POWER", "SOUTH", "2026-03"): 3000,
        ("unattributed", "unattributed", "2026-02"): 777,
    }

    # Every view sums back to the headline, and to reports.revenue.
    for view in ("by_category", "by_depot", "by_month", "by_kind", "cells"):
        assert sum(row["total_cents"] for row in report[view]) == 41777, view
        assert sum(row["gross_cents"] for row in report[view]) == 42778, view
        assert sum(row["credits_cents"] for row in report[view]) == 1001, view
    assert sum(row["charge_count"] for row in report["by_month"]) == 7
    assert sum(row["charge_count"] for row in report["by_kind"]) == 7
    plain = revenue(store, START, END)
    assert plain["total_cents"] == 41777
    assert plain["charge_count"] == 7
    assert {row["depot_code"]: row["total_cents"] for row in plain["by_depot"]} == {
        "NORTH": 10500,
        "SOUTH": 30500,
        "unattributed": 777,
    }
    assert {row["kind"]: row["total_cents"] for row in plain["by_kind"]} == {
        kind: row["total_cents"] for kind, row in kinds.items() if row["charge_count"]
    }


def test_category_revenue_and_rows(store: Store) -> None:
    seed_world(store)
    row = category_revenue(store, "LIFT", START, END)
    assert row["starts_at"] == START
    assert row["category_code"] == "LIFT"
    assert row["total_cents"] == 7500
    assert row["rank"] == 2
    with raises_code(NotFoundError, "category_not_found"):
        category_revenue(store, "NOPE", START, END)
    with raises_code(ValidationError, "bad_code"):
        category_revenue(store, "not a code!", START, END)

    report = revenue_breakdown(store, START, END)
    rows = revenue_rows(report)
    assert rows == report["cells"]
    assert rows is not report["cells"]
    with raises_code(ValidationError, "bad_report"):
        revenue_rows({"cells": [{"category_code": "POWER"}]})
    with raises_code(ValidationError, "bad_report"):
        revenue_rows({})


def test_half_open_boundaries_and_offset_equivalence(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    asset = insert_asset(store, "GEN-1", depot, category)
    rental = _rental(store, customer, [asset])
    _charge(store, rental, "rental", 100, "2026-02-01T00:00:00Z")
    _charge(store, rental, "rental", 200, "2026-03-01T00:00:00Z")
    store.connection.commit()

    report = revenue_breakdown(store, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    assert report["totals"]["total_cents"] == 100
    assert [row["month"] for row in report["by_month"]] == ["2026-02"]

    # The same window written with an offset reads identically.
    shifted = revenue_breakdown(
        store, "2026-02-01T02:00:00+02:00", datetime(2026, 3, 1, tzinfo=UTC)
    )
    assert shifted == report


def test_empty_and_negative_windows(store: Store) -> None:
    insert_depot(store, "NORTH")
    insert_category(store, "POWER")
    store.connection.commit()
    report = revenue_breakdown(store, START, END)
    assert report["totals"]["total_cents"] == 0
    assert report["totals"]["share_percent"] is None
    assert [row["category_code"] for row in report["by_category"]] == ["POWER"]
    assert report["by_category"][0]["share_percent"] is None
    assert report["cells"] == []
    assert [row["total_cents"] for row in report["by_month"]] == [0, 0, 0]


def test_negative_only_window_has_no_shares(store: Store) -> None:
    # A window holding only a credit has no meaningful shares.
    seed_world(store)
    credit_only = revenue_breakdown(store, "2026-02-10T00:00:00Z", "2026-02-11T00:00:00Z")
    assert credit_only["totals"]["total_cents"] == -1001
    assert credit_only["totals"]["gross_cents"] == 0
    assert credit_only["totals"]["credits_cents"] == 1001
    assert all(row["share_percent"] is None for row in credit_only["by_category"])


def test_read_only(store: Store) -> None:
    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log", ())
    revenue_breakdown(store, START, END)
    category_revenue(store, "POWER", START, END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log", ())
    assert before == after


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "code"),
    [
        (END, START, "bad_window"),
        (START, START, "bad_window"),
        ("2026-01-15T00:00:00.500Z", END, "bad_time"),
        ("2026-01-15T00:00:00", END, "bad_time"),
        (datetime(2026, 1, 15), END, "bad_time"),
        (
            datetime(2026, 1, 15, microsecond=1, tzinfo=UTC),
            END,
            "bad_time",
        ),
        ("not-a-time", END, "bad_time"),
        ("1970-01-01T00:00:00Z", "2030-01-01T00:00:00Z", "bad_window"),
    ],
)
def test_refusals(store: Store, starts_at: object, ends_at: object, code: str) -> None:
    with raises_code(ValidationError, code):
        revenue_breakdown(store, starts_at, ends_at)  # type: ignore[arg-type]
