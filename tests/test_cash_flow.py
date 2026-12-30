"""Weekly cash flow: exact in/out, billing beside it, reconciliation."""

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
    insert_returned_rental,
    raises_code,
)
from kitward.cash_flow import cash_flow, cash_flow_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-02-04T00:00:00Z"  # Wednesday; weeks clip at both ends.
END = "2026-02-25T00:00:00Z"


def _seed(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    insert_returned_rental(
        store,
        1,
        cust1,
        [asset],
        checked_out_at="2026-02-04T09:00:00Z",
        due_at="2026-02-06T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        2,
        cust2,
        [asset],
        checked_out_at="2026-02-24T09:00:00Z",
        due_at="2026-02-24T17:00:00Z",
        deposit_held_cents=0,
    )
    # Before the window and exactly at its end: never counted.
    insert_payment(store, cust1, 1, "payment", 99999, "2026-02-03T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 1111, END)
    # Week of Mon 2 Feb (clipped to the 4th).
    insert_charge(store, 1, "rental", 40000, "2026-02-04T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-05T09:00:00Z")
    insert_payment(store, cust1, 1, "deposit", 50000, "2026-02-04T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 30000, "2026-02-06T09:00:00Z")
    # Week of Mon 9 Feb.
    insert_charge(store, 1, "late", 10000, "2026-02-10T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 15000, "2026-02-11T09:00:00Z")
    insert_payment(store, cust1, 1, "refund", 2000, "2026-02-12T09:00:00Z", note="goodwill")
    insert_payment(store, cust1, 1, "writeoff", 3000, "2026-02-12T10:00:00Z")
    insert_payment(
        store, cust1, 1, "refund", 50000, "2026-02-13T09:00:00Z", note="Deposit refund returned"
    )
    # Week of Mon 16 Feb is quiet. Week of Mon 23 Feb clips at the 25th.
    insert_charge(store, 2, "other", 7000, "2026-02-24T09:00:00Z")
    insert_payment(store, cust2, 2, "payment", 7000, "2026-02-24T10:00:00Z")


def test_weekly_cash_flow_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = cash_flow(store, START, END)
    assert audit_count(store) == before  # read-only
    weeks = report["weeks"]
    assert [week["week_start"] for week in weeks] == [
        "2026-02-02T00:00:00Z",
        "2026-02-09T00:00:00Z",
        "2026-02-16T00:00:00Z",
        "2026-02-23T00:00:00Z",
    ]
    assert weeks[0]["starts_at"] == START
    assert weeks[-1]["ends_at"] == END

    first = weeks[0]
    assert first["payments_in_cents"] == 30000
    assert first["deposits_in_cents"] == 50000
    assert first["cash_in_cents"] == 80000
    assert first["cash_out_cents"] == 0
    assert first["net_cash_cents"] == 80000
    assert first["cumulative_net_cash_cents"] == 80000
    assert first["billed_gross_cents"] == 40000
    assert first["billed_credits_cents"] == 5000
    assert first["billed_net_cents"] == 35000
    assert first["receivables_change_cents"] == 5000
    assert first["custody_change_cents"] == 50000
    assert first["collection_percent"] == 85.71
    assert first["payment_count"] == 2
    assert first["charge_count"] == 2

    second = weeks[1]
    assert second["cash_in_cents"] == 15000
    assert second["refunds_out_cents"] == 2000
    assert second["deposit_refunds_out_cents"] == 50000
    assert second["cash_out_cents"] == 52000
    assert second["net_cash_cents"] == -37000
    assert second["cumulative_net_cash_cents"] == 43000
    assert second["writeoff_cents"] == 3000
    assert second["billed_net_cents"] == 10000
    assert second["receivables_change_cents"] == -6000
    assert second["custody_change_cents"] == -50000
    assert second["collection_percent"] == 150.0
    assert second["payment_count"] == 4

    quiet = weeks[2]
    assert quiet["net_cash_cents"] == 0
    assert quiet["cumulative_net_cash_cents"] == 43000
    assert quiet["collection_percent"] is None
    assert quiet["payment_count"] == 0
    assert quiet["charge_count"] == 0

    last = weeks[3]
    assert last["net_cash_cents"] == 7000
    assert last["cumulative_net_cash_cents"] == 50000
    assert last["receivables_change_cents"] == 0
    assert last["collection_percent"] == 100.0

    totals = report["totals"]
    assert totals["payments_in_cents"] == 52000
    assert totals["deposits_in_cents"] == 50000
    assert totals["cash_in_cents"] == 102000
    assert totals["cash_out_cents"] == 52000
    assert totals["net_cash_cents"] == 50000
    assert totals["writeoff_cents"] == 3000
    assert totals["billed_gross_cents"] == 57000
    assert totals["billed_credits_cents"] == 5000
    assert totals["billed_net_cents"] == 52000
    assert totals["receivables_change_cents"] == -1000
    assert totals["custody_change_cents"] == 0
    assert totals["collection_percent"] == 100.0
    assert totals["payment_count"] == 7
    assert totals["charge_count"] == 4
    assert totals["week_count"] == 4
    assert totals["positive_weeks"] == 2
    assert totals["negative_weeks"] == 1
    # Every weekly figure sums to its headline total.
    for key in ("cash_in_cents", "cash_out_cents", "net_cash_cents", "billed_net_cents"):
        assert sum(week[key] for week in weeks) == totals[key]


def test_customer_filter(store: Store) -> None:
    _seed(store)
    report = cash_flow(store, START, END, customer_code="CUST-1")
    assert report["customer_code"] == "CUST-1"
    totals = report["totals"]
    assert totals["payments_in_cents"] == 45000
    assert totals["billed_net_cents"] == 45000
    assert totals["net_cash_cents"] == 43000
    assert totals["payment_count"] == 6
    assert totals["charge_count"] == 3
    with raises_code(NotFoundError, "customer_not_found"):
        cash_flow(store, START, END, customer_code="NOPE")


def test_offset_text_equivalent(store: Store) -> None:
    _seed(store)
    plain = cash_flow(store, START, END)
    offset = cash_flow(store, "2026-02-04T02:00:00+02:00", "2026-02-25T02:00:00+02:00")
    assert offset == plain


def test_empty_store_zero_filled(store: Store) -> None:
    report = cash_flow(store, "2026-02-02T00:00:00Z", "2026-02-16T00:00:00Z")
    assert len(report["weeks"]) == 2
    assert report["totals"]["net_cash_cents"] == 0
    assert report["totals"]["collection_percent"] is None
    assert report["totals"]["positive_weeks"] == 0
    assert report["totals"]["negative_weeks"] == 0


def test_rows_flatten_and_foreign_refused(store: Store) -> None:
    _seed(store)
    report = cash_flow(store, START, END)
    rows = cash_flow_rows(report)
    assert rows == report["weeks"]
    assert rows[1]["net_cash_cents"] == -37000
    with raises_code(ValidationError, "bad_report"):
        cash_flow_rows({"weeks": "nope"})
    with raises_code(ValidationError, "bad_report"):
        cash_flow_rows({"totals": {}})


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "code"),
    [
        (END, START, "bad_window"),
        (START, START, "bad_window"),
        ("2026-02-04T00:00:00.500Z", END, "bad_time"),
        (START, "2026-02-25T00:00:00", "bad_time"),
        ("not-a-time", END, "bad_time"),
        ("2020-01-06T00:00:00Z", "2031-01-06T00:00:00Z", "bad_window"),
    ],
)
def test_validation_matrix(store: Store, starts_at: str, ends_at: str, code: str) -> None:
    with raises_code(ValidationError, code):
        cash_flow(store, starts_at, ends_at)
