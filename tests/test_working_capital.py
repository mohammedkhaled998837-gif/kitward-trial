"""Working capital: exact stocks, ratios, obligations and trend."""

from __future__ import annotations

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
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.working_capital import working_capital_report, working_capital_rows

AS_OF = "2026-07-01T00:00:00Z"


def _seed(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    cust3 = insert_customer(store, "CUST-3")
    cust4 = insert_customer(store, "CUST-4")
    insert_returned_rental(
        store,
        1,
        cust1,
        [asset],
        checked_out_at="2026-06-01T09:00:00Z",
        due_at="2026-06-03T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        2,
        cust2,
        [asset],
        checked_out_at="2026-05-01T09:00:00Z",
        due_at="2026-05-03T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        3,
        cust3,
        [asset],
        checked_out_at="2026-06-05T09:00:00Z",
        due_at="2026-06-06T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        4,
        cust4,
        [asset],
        checked_out_at="2026-06-15T09:00:00Z",
        due_at="2026-06-16T09:00:00Z",
        deposit_held_cents=10000,
    )
    # Checked out after as_of: its deposit was not held then.
    insert_returned_rental(
        store,
        5,
        cust1,
        [asset],
        checked_out_at="2026-07-05T09:00:00Z",
        due_at="2026-07-06T09:00:00Z",
        deposit_held_cents=99999,
    )
    insert_charge(store, 1, "rental", 100000, "2026-06-03T09:00:00Z")
    insert_charge(store, 1, "damage", -10000, "2026-06-04T09:00:00Z")
    insert_payment(store, cust1, 1, "deposit", 50000, "2026-06-01T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 40000, "2026-06-10T09:00:00Z")
    insert_payment(
        store,
        cust1,
        1,
        "refund",
        20000,
        "2026-06-20T09:00:00Z",
        note="Deposit refund partial",
    )
    insert_charge(store, 2, "rental", 30000, "2026-05-03T09:00:00Z")
    insert_payment(store, cust2, 2, "payment", 45000, "2026-05-10T09:00:00Z")
    insert_payment(store, cust2, 2, "refund", 5000, "2026-05-12T09:00:00Z")
    insert_charge(store, 3, "rental", 20000, "2026-06-06T09:00:00Z")
    insert_payment(store, cust3, 3, "writeoff", 20000, "2026-06-25T09:00:00Z")
    insert_payment(
        store,
        cust4,
        4,
        "refund",
        13000,
        "2026-06-17T09:00:00Z",
        note="deposit refund",
    )
    # Recorded after as_of: invisible to the snapshot.
    insert_charge(store, 1, "rental", 77777, "2026-07-02T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 50000, "2026-07-02T10:00:00Z")

    vendor = insert_vendor(store, "VEND-1", "Vendor One")
    insert_purchase_order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at="2026-06-10T09:00:00Z",
        quantity=10,
        received=4,
        unit_cost_cents=10000,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="received",
        ordered_at="2026-05-01T09:00:00Z",
        quantity=2,
        received=2,
        unit_cost_cents=5000,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="draft",
        ordered_at=None,
        quantity=5,
        received=0,
        unit_cost_cents=1000,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="cancelled",
        ordered_at="2026-06-01T09:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=2000,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at=None,
        quantity=1,
        received=0,
        unit_cost_cents=7000,
    )
    insert_purchase_order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at="2026-08-01T09:00:00Z",
        quantity=3,
        received=0,
        unit_cost_cents=9000,
    )


def test_working_capital_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = working_capital_report(store, as_of=AS_OF, months=3)
    assert audit_count(store) == before
    totals = report["totals"]
    assert totals["receivables_cents"] == 50000
    assert totals["customer_credit_cents"] == 10000
    assert totals["net_receivables_cents"] == 40000
    assert totals["deposit_custody_held_cents"] == 30000
    assert totals["deposit_over_refunded_cents"] == 3000
    assert totals["net_deposit_custody_cents"] == 27000
    assert totals["current_assets_cents"] == 53000
    assert totals["current_liabilities_cents"] == 40000
    assert totals["net_working_capital_cents"] == 13000
    assert totals["current_ratio"] == 1.33
    assert totals["band"] == "adequate"
    assert totals["custody_coverage_ratio"] == 1.67
    assert totals["customer_count"] == 4
    assert totals["owing_customer_count"] == 1
    assert totals["credit_customer_count"] == 1
    assert totals["custody_customer_count"] == 1
    assert totals["top1_receivable_cents"] == 50000
    assert totals["top1_share_percent"] == 100.0
    assert totals["top5_share_percent"] == 100.0
    # Trailing flow and the stock measured against it.
    assert totals["trailing_billed_gross_cents"] == 150000
    assert totals["trailing_billed_credits_cents"] == 10000
    assert totals["trailing_billed_net_cents"] == 140000
    assert totals["trailing_charge_count"] == 4
    assert totals["days_sales_outstanding"] == 130.36
    assert totals["receivables_percent_of_trailing_billed"] == 35.71
    assert totals["net_working_capital_percent_of_trailing_billed"] == 9.29
    # Identity: net receivables = billed net - settlements
    # (40000 + 45000 - 5000 refund + 20000 writeoff = 100000).
    assert totals["net_receivables_cents"] == 140000 - 100000

    obligations = report["purchase_obligations"]
    assert obligations["received_cents"] == 50000
    assert obligations["unreceived_commitments_cents"] == 60000
    assert obligations["total_cents"] == 110000
    assert obligations["open_order_count"] == 1
    assert obligations["received_order_count"] == 1
    assert obligations["draft_order_count"] == 1
    assert obligations["cancelled_order_count"] == 1
    assert obligations["undated_order_count"] == 1
    assert obligations["by_vendor"] == [
        {
            "vendor_code": "VEND-1",
            "vendor_name": "Vendor One",
            "received_cents": 50000,
            "unreceived_cents": 60000,
            "total_cents": 110000,
            "order_count": 2,
        }
    ]
    assert totals["working_capital_after_received_payables_cents"] == -37000
    assert totals["working_capital_after_all_commitments_cents"] == -97000
    assert totals["current_ratio_after_received_payables"] == 0.59

    customers = {entry["customer_code"]: entry for entry in report["customers"]}
    assert customers["CUST-1"]["balance_cents"] == 50000
    assert customers["CUST-1"]["deposit_custody_cents"] == 30000
    assert customers["CUST-1"]["net_position_cents"] == 20000
    assert customers["CUST-1"]["rank"] == 1
    assert customers["CUST-2"]["balance_cents"] == -10000
    assert customers["CUST-2"]["customer_credit_cents"] == 10000
    assert customers["CUST-3"]["balance_cents"] == 0
    assert customers["CUST-4"]["deposit_custody_cents"] == -3000
    assert customers["CUST-4"]["over_refunded_cents"] == 3000
    assert customers["CUST-4"]["net_position_cents"] == 3000


def test_trend_and_past_instant(store: Store) -> None:
    _seed(store)
    report = working_capital_report(store, as_of=AS_OF, months=3)
    trend = report["trend"]
    assert [point["as_of"] for point in trend] == [
        "2026-04-30T23:59:59Z",
        "2026-05-31T23:59:59Z",
        "2026-06-30T23:59:59Z",
        "2026-07-01T00:00:00Z",
    ]
    assert [point["net_working_capital_cents"] for point in trend] == [
        0,
        -10000,
        13000,
        13000,
    ]
    assert [point["change_cents"] for point in trend] == [None, -10000, 23000, 0]
    assert trend[0]["current_ratio"] is None
    assert trend[1]["customer_credit_cents"] == 10000
    assert trend[1]["current_ratio"] == 0.0
    assert trend[-1]["receivables_cents"] == report["totals"]["receivables_cents"]

    past = working_capital_report(store, as_of="2026-05-31T23:59:59Z")
    assert past["totals"]["net_working_capital_cents"] == -10000
    assert past["totals"]["receivables_cents"] == 0
    assert past["totals"]["band"] == "strained"


def test_limit_rows_and_offset(store: Store) -> None:
    _seed(store)
    limited = working_capital_report(store, as_of=AS_OF, limit=2)
    assert [entry["customer_code"] for entry in limited["customers"]] == [
        "CUST-1",
        "CUST-2",
    ]
    assert limited["customer_count"] == 4
    assert limited["totals"]["receivables_cents"] == 50000

    rows = working_capital_rows(limited)
    assert sum(row["signed_cents"] for row in rows[:4]) == 13000
    assert rows[4]["component"] == "net_working_capital"
    assert rows[4]["signed_cents"] == 13000
    assert rows[5]["signed_cents"] == -50000
    assert rows[6]["signed_cents"] == -60000
    with raises_code(ValidationError, "bad_report"):
        working_capital_rows({"totals": {}})

    offset = working_capital_report(store, as_of="2026-07-01T02:00:00+02:00")
    assert offset["as_of"] == AS_OF
    assert offset["totals"] == working_capital_report(store, as_of=AS_OF)["totals"]


def test_empty_store(store: Store) -> None:
    report = working_capital_report(store, as_of=AS_OF)
    totals = report["totals"]
    assert totals["net_working_capital_cents"] == 0
    assert totals["current_ratio"] is None
    assert totals["band"] == "unrated"
    assert totals["days_sales_outstanding"] is None
    assert totals["top1_share_percent"] is None
    assert report["customers"] == []
    assert report["purchase_obligations"]["total_cents"] == 0
    assert all(point["net_working_capital_cents"] == 0 for point in report["trend"])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"trailing_days": 0},
        {"trailing_days": 3651},
        {"months": 0},
        {"months": 37},
        {"limit": 0},
        {"limit": 1001},
        {"limit": True},
    ],
)
def test_validation_matrix(store: Store, kwargs: dict[str, object]) -> None:
    with raises_code(ValidationError, "bad_int"):
        working_capital_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]


def test_absurd_and_fractional_inputs(store: Store) -> None:
    with raises_code(ValidationError, "bad_int"):
        working_capital_report(store, as_of=AS_OF, limit=10**5000)
    with raises_code(ValidationError, "bad_time"):
        working_capital_report(store, as_of="2026-07-01T00:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        working_capital_report(store, as_of="2026-07-01T00:00:00")
