"""Cash conversion cycle: exact legs, identity, honest None legs."""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from typing import Any

import pytest

from conftest import (
    audit_count,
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
from kitward.cash_conversion import (
    cash_conversion_report,
    cash_conversion_rows,
    customer_cash_conversion,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-02-01T00:00:00Z"
END = "2026-03-03T00:00:00Z"  # 30-day window.


def _seed(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", depot, category, replacement_cents=900000)
    insert_asset(store, "SAW-1", depot, category, replacement_cents=300000, status="maintenance")
    insert_asset(store, "OLD-1", depot, category, replacement_cents=500000, status="retired")
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    insert_customer(store, "QUIET")
    insert_returned_rental(
        store,
        1,
        cust1,
        [gen],
        checked_out_at="2026-01-10T09:00:00Z",
        due_at="2026-01-12T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        2,
        cust2,
        [gen],
        checked_out_at="2026-01-10T09:00:00Z",
        due_at="2026-01-12T09:00:00Z",
        deposit_held_cents=0,
    )
    # Before the window: CUST-1 owes 30000, CUST-2 is 5000 in credit.
    insert_charge(store, 1, "rental", 40000, "2026-01-15T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 10000, "2026-01-20T09:00:00Z")
    insert_charge(store, 2, "rental", 20000, "2026-01-15T09:00:00Z")
    insert_payment(store, cust2, 2, "payment", 25000, "2026-01-20T09:00:00Z")
    # In the window. Deposit movements are custody, never settlement.
    insert_charge(store, 1, "rental", 60000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "damage", -10000, "2026-02-06T09:00:00Z")
    insert_payment(store, cust1, 1, "deposit", 50000, "2026-02-05T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 30000, "2026-02-10T09:00:00Z")
    insert_payment(store, cust1, 1, "refund", 5000, "2026-02-11T09:00:00Z", note="goodwill")
    insert_payment(store, cust1, 1, "writeoff", 5000, "2026-02-12T09:00:00Z")
    insert_payment(store, cust1, 1, "refund", 50000, "2026-02-20T09:00:00Z", note="Deposit refund")
    insert_charge(store, 2, "rental", 30000, "2026-02-07T09:00:00Z")
    insert_payment(store, cust2, 2, "payment", 10000, "2026-02-15T09:00:00Z")
    # Exactly at the end: belongs to the next window.
    insert_charge(store, 1, "rental", 7777, END)
    # Supplier commitments: 60000 unreceived at opening, 100000
    # ordered in the window and still unreceived at closing.
    vendor = insert_vendor(store, "ACME", "Acme")
    insert_purchase_order(
        store,
        vendor,
        category,
        status="partially_received",
        ordered_at="2026-01-10T09:00:00Z",
        quantity=10,
        received=4,
        unit_cost_cents=10000,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at="2026-02-10T09:00:00Z",
        quantity=5,
        received=0,
        unit_cost_cents=20000,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at=None,
        quantity=1,
        received=0,
        unit_cost_cents=99900,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="draft",
        ordered_at="2026-02-10T09:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=88800,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="cancelled",
        ordered_at="2026-02-10T09:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=77700,
    )


def test_cash_conversion_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = cash_conversion_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert report["window_days"] == 30.0
    # DSO 47500/80000*30, fleet 1200000/80000*30, supplier
    # 110000/100000*30; cycle is their signed sum.
    assert report["receivables_days"] == 17.81
    assert report["fleet_days"] == 450.0
    assert report["supplier_days"] == 33.0
    assert report["cash_conversion_days"] == 434.81
    assert report["band"] == "slow"
    assert report["flags"] == ["receivables_growing"]

    totals = report["totals"]
    assert totals["opening_receivables_cents"] == 30000
    assert totals["closing_receivables_cents"] == 65000
    assert totals["average_receivables_cents"] == 47500.0
    assert totals["opening_customer_credit_cents"] == 5000
    assert totals["closing_customer_credit_cents"] == 0
    assert totals["billed_gross_cents"] == 90000
    assert totals["billed_credits_cents"] == 10000
    assert totals["billed_net_cents"] == 80000
    assert totals["collected_cents"] == 35000
    assert totals["writeoff_cents"] == 5000
    # The receivables identity holds to the cent.
    assert totals["closing_net_receivables_cents"] == (
        totals["opening_net_receivables_cents"]
        + totals["billed_net_cents"]
        - totals["collected_cents"]
        - totals["writeoff_cents"]
    )
    assert totals["opening_fleet_cents"] == 1200000
    assert totals["closing_fleet_cents"] == 1200000
    assert totals["closing_rentable_assets"] == 2
    assert totals["closing_excluded_assets"] == 1
    assert totals["opening_commitment_cents"] == 60000
    assert totals["closing_commitment_cents"] == 160000
    assert totals["ordered_cents"] == 100000
    assert totals["received_cents"] == 0
    assert totals["undated_orders"] == 1
    assert totals["draft_orders"] == 1
    assert totals["cancelled_orders"] == 1
    assert totals["customer_count"] == 2

    customers = report["customers"]
    assert [row["customer_code"] for row in customers] == ["CUST-1", "CUST-2"]
    assert customers[0]["rank"] == 1
    assert customers[0]["average_receivables_cents"] == 40000.0
    assert customers[0]["share_of_average_receivables_percent"] == 84.21
    assert customers[0]["closing_balance_cents"] == 50000
    assert customers[1]["average_receivables_cents"] == 7500.0
    assert customers[1]["share_of_average_receivables_percent"] == 15.79
    assert customers[1]["opening_balance_cents"] == -5000

    months = report["by_month"]
    assert [row["month"] for row in months] == ["2026-02", "2026-03"]
    assert months[0]["billed_net_cents"] == 80000
    assert months[0]["collected_cents"] == 35000
    assert months[0]["writeoff_cents"] == 5000
    assert months[1]["billed_net_cents"] == 0
    assert months[1]["ends_at"] == END


def test_limit_and_single_customer(store: Store) -> None:
    _seed(store)
    limited = cash_conversion_report(store, START, END, limit=1)
    assert [row["customer_code"] for row in limited["customers"]] == ["CUST-1"]
    assert limited["totals"]["customer_count"] == 2
    assert limited["cash_conversion_days"] == 434.81

    single = customer_cash_conversion(store, "CUST-2", START, END)
    assert single["rank"] == 2
    assert single["billed_net_cents"] == 30000
    quiet = customer_cash_conversion(store, "QUIET", START, END)
    assert quiet["rank"] is None
    assert quiet["average_receivables_cents"] == 0.0
    with raises_code(NotFoundError, "customer_not_found"):
        customer_cash_conversion(store, "NOPE", START, END)

    rows = cash_conversion_rows(limited)
    assert rows[0]["customer_code"] == "CUST-1"
    with raises_code(ValidationError, "bad_report"):
        cash_conversion_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        cash_conversion_rows({})


def test_offset_text_equivalence(store: Store) -> None:
    _seed(store)
    plain = cash_conversion_report(store, START, END)
    offset = cash_conversion_report(store, "2026-02-01T02:00:00+02:00", "2026-03-03T02:00:00+02:00")
    assert offset == plain


def test_empty_store_unrated(store: Store) -> None:
    report = cash_conversion_report(store, START, END)
    assert report["receivables_days"] is None
    assert report["fleet_days"] is None
    assert report["supplier_days"] is None
    assert report["cash_conversion_days"] is None
    assert report["band"] == "unrated"
    assert report["flags"] == ["no_billing", "no_supplier_orders"]
    assert report["customers"] == []
    assert report["totals"]["billed_net_cents"] == 0


def test_negative_billing_no_invented_legs(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    cust = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store,
        1,
        cust,
        [asset],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-03T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 1, "damage", -5000, "2026-02-05T09:00:00Z")
    report = cash_conversion_report(store, START, END)
    assert report["totals"]["billed_net_cents"] == -5000
    assert report["receivables_days"] is None
    assert report["fleet_days"] is None
    assert report["band"] == "unrated"
    assert "negative_billing" in report["flags"]


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "limit", "code"),
    [
        ("2026-02-01T00:00:00.500Z", END, None, "bad_time"),
        (datetime(2026, 2, 1), END, None, "bad_time"),
        (datetime(2026, 2, 1, tzinfo=_Offsetless()), END, None, "bad_time"),
        (END, START, None, "bad_window"),
        (START, START, None, "bad_window"),
        ("2026-02-01T00:00:00Z", "2037-01-01T00:00:00Z", None, "bad_window"),
        (START, END, 0, "bad_int"),
        (START, END, 1001, "bad_int"),
        (START, END, True, "bad_int"),
    ],
)
def test_validation_matrix(
    store: Store, starts_at: Any, ends_at: Any, limit: Any, code: str
) -> None:
    with raises_code(ValidationError, code):
        cash_conversion_report(store, starts_at, ends_at, limit=limit)
    # Absurd digit counts are refused without rendering the value;
    # kept out of parametrize so its id never formats the number.
    with raises_code(ValidationError, "bad_int"):
        cash_conversion_report(store, START, END, limit=10**5000)
