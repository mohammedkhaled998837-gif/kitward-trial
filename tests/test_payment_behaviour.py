"""Payment behaviour: exact sizes, methods, cadence and custody."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.payment_behaviour import (
    customer_payment_behaviour,
    payment_behaviour_report,
    payment_behaviour_rows,
)
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"


def _event(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    at: str,
    *,
    method: str = "",
    note: str = "",
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
        "method, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (customer_id, rental_id, kind, amount_cents, method, note, at),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    payer1 = insert_customer(store, "PAYER-1")
    payer2 = insert_customer(store, "PAYER-2")
    insert_customer(store, "QUIET-1")
    blocked = insert_customer(store, "BLOCKED-1", blocked=1)

    insert_returned_rental(
        store,
        1,
        payer1,
        [gen],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-05T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        2,
        payer1,
        [gen],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-05T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        3,
        payer2,
        [gen],
        checked_out_at="2026-01-10T09:00:00Z",
        due_at="2026-01-12T09:00:00Z",
        deposit_held_cents=50000,
    )

    # PAYER-1: four Monday payments a fortnight apart, one untied.
    _event(store, payer1, 1, "deposit", 50000, "2026-01-02T09:00:00Z")
    _event(store, payer1, 1, "payment", 10000, "2026-01-05T09:00:00Z", method="Card")
    _event(
        store,
        payer1,
        1,
        "refund",
        50000,
        "2026-01-12T09:00:00Z",
        note="Deposit refund on return",
    )
    _event(store, payer1, 1, "payment", 20000, "2026-01-19T09:00:00Z", method="card")
    _event(store, payer1, None, "payment", 30000, "2026-02-02T09:00:00Z", method="Bank Transfer")
    _event(store, payer1, 2, "payment", 40000, "2026-02-16T09:00:00Z", method="card")
    _event(store, payer1, 2, "refund", 5000, "2026-02-20T09:00:00Z", note="goodwill")

    # PAYER-2: one large cash payment, a write-off, an untied deposit
    # refund whose lag cannot be measured. The two payments outside
    # the window must never appear.
    _event(store, payer2, 3, "payment", 999999, "2025-12-31T09:00:00Z", method="cash")
    _event(store, payer2, 3, "payment", 150000, "2026-01-12T09:00:00Z", method="cash")
    _event(store, payer2, None, "refund", 10000, "2026-01-20T09:00:00Z", note="deposit refund")
    _event(store, payer2, 3, "writeoff", 25000, "2026-03-01T09:00:00Z")
    _event(store, payer2, 3, "payment", 888888, END, method="cash")

    # BLOCKED-1: two small weekend payments, 85 days apart.
    _event(store, blocked, None, "payment", 4000, "2026-01-03T09:00:00Z", method="card")
    _event(store, blocked, None, "payment", 6000, "2026-03-29T09:00:00Z", method="card")


def _row(report: dict, code: str) -> dict:
    return next(row for row in report["customers"] if row["customer_code"] == code)


def test_customer_behaviour_exact(store: Store) -> None:
    _seed(store)
    report = payment_behaviour_report(store, START, END)
    assert [row["customer_code"] for row in report["customers"]] == [
        "PAYER-2",
        "PAYER-1",
        "BLOCKED-1",
        "QUIET-1",
    ]

    payer1 = _row(report, "PAYER-1")
    assert payer1["rank"] == 2
    assert payer1["band"] == "regular"
    assert payer1["reasons"] == ["refunded", "untied_payments", "instalment_payer"]
    assert payer1["payment_count"] == 4
    assert payer1["paid_cents"] == 100000
    assert payer1["mean_payment_cents"] == 25000.0
    assert payer1["median_payment_cents"] == 25000.0
    assert payer1["smallest_payment_cents"] == 10000
    assert payer1["largest_payment_cents"] == 40000
    assert payer1["size_buckets"] == [
        {"bucket": "under_50", "count": 0, "cents": 0, "share_percent": 0.0},
        {"bucket": "50_to_200", "count": 1, "cents": 10000, "share_percent": 25.0},
        {"bucket": "200_to_1000", "count": 3, "cents": 90000, "share_percent": 75.0},
        {"bucket": "over_1000", "count": 0, "cents": 0, "share_percent": 0.0},
    ]
    assert payer1["methods"] == [
        {"method": "card", "count": 3, "cents": 70000, "share_percent": 70.0},
        {"method": "bank transfer", "count": 1, "cents": 30000, "share_percent": 30.0},
    ]
    assert payer1["tied_payment_count"] == 3
    assert payer1["tied_cents"] == 70000
    assert payer1["untied_payment_count"] == 1
    assert payer1["untied_cents"] == 30000
    assert payer1["rentals_paid"] == 2
    assert payer1["instalment_rentals"] == 1
    assert payer1["max_payments_on_one_rental"] == 2
    assert payer1["first_payment_at"] == "2026-01-05T09:00:00Z"
    assert payer1["last_payment_at"] == "2026-02-16T09:00:00Z"
    assert payer1["mean_gap_days"] == 14.0
    assert payer1["median_gap_days"] == 14.0
    assert payer1["active_months"] == 2
    assert payer1["payments_per_active_month"] == 2.0
    assert payer1["by_weekday"][0] == {"weekday": "monday", "count": 4}
    assert payer1["weekend_share_percent"] == 0.0
    assert payer1["refund_count"] == 1
    assert payer1["refunded_cents"] == 5000
    assert payer1["writeoff_cents"] == 0
    assert payer1["deposit_received_cents"] == 50000
    assert payer1["deposit_refunded_cents"] == 50000
    assert payer1["deposit_refund_lag"] == {
        "measured_count": 1,
        "unmeasured_count": 0,
        "mean_days": 7.0,
        "median_days": 7.0,
        "max_days": 7.0,
    }
    assert payer1["net_cash_cents"] == 95000
    assert payer1["net_settlement_cents"] == 95000

    payer2 = _row(report, "PAYER-2")
    assert payer2["rank"] == 1
    assert payer2["band"] == "one_off"
    assert payer2["reasons"] == ["uses_writeoffs"]
    assert payer2["payment_count"] == 1
    assert payer2["paid_cents"] == 150000
    assert payer2["median_gap_days"] is None
    assert payer2["methods"] == [
        {"method": "cash", "count": 1, "cents": 150000, "share_percent": 100.0}
    ]
    assert payer2["size_buckets"][3]["count"] == 1
    assert payer2["deposit_refund_lag"]["measured_count"] == 0
    assert payer2["deposit_refund_lag"]["unmeasured_count"] == 1
    assert payer2["deposit_refund_lag"]["mean_days"] is None
    assert payer2["net_cash_cents"] == 140000
    assert payer2["net_settlement_cents"] == 175000

    blocked = _row(report, "BLOCKED-1")
    assert blocked["band"] == "occasional"
    assert blocked["reasons"] == ["untied_payments", "weekend_payer", "blocked"]
    assert blocked["paid_cents"] == 10000
    assert blocked["mean_payment_cents"] == 5000.0
    assert blocked["median_gap_days"] == 85.0
    assert blocked["weekend_share_percent"] == 100.0
    assert blocked["by_weekday"][5] == {"weekday": "saturday", "count": 1}
    assert blocked["by_weekday"][6] == {"weekday": "sunday", "count": 1}

    quiet = _row(report, "QUIET-1")
    assert quiet["band"] == "no_payments"
    assert quiet["payment_count"] == 0
    assert quiet["paid_cents"] == 0
    assert quiet["mean_payment_cents"] is None
    assert quiet["weekend_share_percent"] is None
    assert quiet["net_cash_cents"] == 0


def test_totals_methods_weekdays_months_exact(store: Store) -> None:
    _seed(store)
    report = payment_behaviour_report(store, START, END)
    totals = report["totals"]
    assert totals["customer_count"] == 4
    assert totals["customers_with_payments"] == 3
    assert totals["payment_count"] == 7
    assert totals["paid_cents"] == 260000
    assert totals["mean_payment_cents"] == 37142.86
    assert totals["median_payment_cents"] == 20000.0
    assert totals["refunded_cents"] == 5000
    assert totals["writeoff_cents"] == 25000
    assert totals["deposit_received_cents"] == 50000
    assert totals["deposit_refunded_cents"] == 60000
    assert totals["net_cash_cents"] == 245000
    assert totals["net_settlement_cents"] == 280000
    assert totals["weekend_share_percent"] == 28.57
    assert totals["deposit_refund_lag"]["measured_count"] == 1
    assert totals["deposit_refund_lag"]["unmeasured_count"] == 1
    assert totals["deposit_refund_lag"]["mean_days"] == 7.0

    assert report["by_band"] == [
        {"band": "regular", "count": 1},
        {"band": "sporadic", "count": 0},
        {"band": "occasional", "count": 1},
        {"band": "one_off", "count": 1},
        {"band": "no_payments", "count": 1},
    ]
    assert report["by_method"] == [
        {"method": "cash", "count": 1, "cents": 150000, "share_percent": 57.69},
        {"method": "card", "count": 5, "cents": 80000, "share_percent": 30.77},
        {"method": "bank transfer", "count": 1, "cents": 30000, "share_percent": 11.54},
    ]
    assert [row["count"] for row in report["by_weekday"]] == [5, 0, 0, 0, 0, 1, 1]
    assert report["by_month"] == [
        {
            "month": "2026-01",
            "starts_at": START,
            "ends_at": "2026-02-01T00:00:00Z",
            "payment_count": 4,
            "paid_cents": 184000,
            "refunded_cents": 0,
            "writeoff_cents": 0,
            "deposit_received_cents": 50000,
            "deposit_refunded_cents": 60000,
            "net_cash_cents": 174000,
        },
        {
            "month": "2026-02",
            "starts_at": "2026-02-01T00:00:00Z",
            "ends_at": "2026-03-01T00:00:00Z",
            "payment_count": 2,
            "paid_cents": 70000,
            "refunded_cents": 5000,
            "writeoff_cents": 0,
            "deposit_received_cents": 0,
            "deposit_refunded_cents": 0,
            "net_cash_cents": 65000,
        },
        {
            "month": "2026-03",
            "starts_at": "2026-03-01T00:00:00Z",
            "ends_at": END,
            "payment_count": 1,
            "paid_cents": 6000,
            "refunded_cents": 0,
            "writeoff_cents": 25000,
            "deposit_received_cents": 0,
            "deposit_refunded_cents": 0,
            "net_cash_cents": 6000,
        },
    ]
    # Every view reconciles with the totals.
    assert sum(row["paid_cents"] for row in report["customers"]) == totals["paid_cents"]
    assert sum(row["paid_cents"] for row in report["by_month"]) == totals["paid_cents"]
    assert sum(row["cents"] for row in report["by_method"]) == totals["paid_cents"]


def test_sporadic_band_and_slow_deposit_refund(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    slow = insert_customer(store, "SLOW-1")
    insert_returned_rental(
        store,
        1,
        slow,
        [gen],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-05T09:00:00Z",
        deposit_held_cents=50000,
    )
    _event(store, slow, 1, "payment", 10000, "2026-01-05T09:00:00Z")
    _event(store, slow, 1, "payment", 10000, "2026-03-16T09:00:00Z")
    _event(store, slow, 1, "payment", 10000, "2026-05-25T09:00:00Z")
    _event(store, slow, 1, "refund", 50000, "2026-02-04T09:00:00Z", note="deposit refund")
    report = payment_behaviour_report(store, START, "2026-06-01T00:00:00Z")
    row = _row(report, "SLOW-1")
    assert row["band"] == "sporadic"
    assert row["median_gap_days"] == 70.0
    assert row["methods"] == [
        {"method": "unspecified", "count": 3, "cents": 30000, "share_percent": 100.0}
    ]
    assert row["deposit_refund_lag"]["mean_days"] == 30.0
    assert row["reasons"] == ["instalment_payer", "slow_deposit_refund"]


def test_single_customer_filter_and_limit(store: Store) -> None:
    _seed(store)
    single = customer_payment_behaviour(store, "PAYER-1", START, END)
    assert single["customer"]["rank"] == 2
    assert single["customer"]["paid_cents"] == 100000
    quiet = customer_payment_behaviour(store, "QUIET-1", START, END)
    assert quiet["customer"]["band"] == "no_payments"
    with raises_code(NotFoundError, "customer_not_found"):
        customer_payment_behaviour(store, "NOPE-1", START, END)

    filtered = payment_behaviour_report(store, START, END, customer_code="PAYER-1")
    assert [row["customer_code"] for row in filtered["customers"]] == ["PAYER-1"]
    assert filtered["totals"]["paid_cents"] == 100000
    assert filtered["totals"]["customer_count"] == 1
    with raises_code(NotFoundError, "customer_not_found"):
        payment_behaviour_report(store, START, END, customer_code="NOPE-1")

    limited = payment_behaviour_report(store, START, END, limit=2)
    assert [row["customer_code"] for row in limited["customers"]] == ["PAYER-2", "PAYER-1"]
    assert limited["totals"]["paid_cents"] == 260000
    assert limited["totals"]["customer_count"] == 4


def test_rows_flatten_and_foreign_refusal(store: Store) -> None:
    _seed(store)
    rows = payment_behaviour_rows(payment_behaviour_report(store, START, END))
    assert rows[0] == {
        "rank": 1,
        "customer_code": "PAYER-2",
        "band": "one_off",
        "payment_count": 1,
        "paid_cents": 150000,
        "mean_payment_cents": 150000.0,
        "median_payment_cents": 150000.0,
        "median_gap_days": None,
        "weekend_share_percent": 0.0,
        "refunded_cents": 0,
        "writeoff_cents": 25000,
        "deposit_refunded_cents": 10000,
        "net_cash_cents": 140000,
        "net_settlement_cents": 175000,
        "reasons": "uses_writeoffs",
    }
    with raises_code(ValidationError, "bad_report"):
        payment_behaviour_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        payment_behaviour_rows({})


def test_offset_equivalence_and_read_only(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    plain = payment_behaviour_report(store, START, END)
    offset = payment_behaviour_report(
        store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00"
    )
    aware = payment_behaviour_report(
        store,
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 4, 1, tzinfo=timezone.utc),
    )
    assert offset == plain
    assert aware == plain
    assert audit_count(store) == before


def test_empty_store(store: Store) -> None:
    report = payment_behaviour_report(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["payment_count"] == 0
    assert report["totals"]["paid_cents"] == 0
    assert report["totals"]["mean_payment_cents"] is None
    assert report["totals"]["weekend_share_percent"] is None
    assert [row["paid_cents"] for row in report["by_month"]] == [0, 0, 0]


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "code"),
    [
        (END, START, "bad_window"),
        (START, START, "bad_window"),
        ("2026-01-01T00:00:00.500Z", END, "bad_time"),
        ("2026-01-01T00:00:00", END, "bad_time"),
        (datetime(2026, 1, 1), END, "bad_time"),
        (START, "not-a-time", "bad_time"),
    ],
)
def test_window_validation(store: Store, starts_at: object, ends_at: object, code: str) -> None:
    with raises_code(ValidationError, code):
        payment_behaviour_report(store, starts_at, ends_at)  # type: ignore[arg-type]


@pytest.mark.parametrize("limit", [0, -1, 1001, True, pytest.param(10**5000, id="absurd")])
def test_limit_validation(store: Store, limit: int) -> None:
    with raises_code(ValidationError, "bad_int"):
        payment_behaviour_report(store, START, END, limit=limit)
