"""Customer lifetime value trend, exact cumulative figures."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.customer_lifetime_trend import (
    customer_lifetime_trend,
    lifetime_trend_report,
    lifetime_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"


def _customer(store: Store, code: str, *, registered_at: str = "2025-01-01T09:00:00Z") -> int:
    customer_id = insert_customer(store, code)
    store.connection.execute(
        "UPDATE customers SET created_at = ? WHERE id = ?", (registered_at, customer_id)
    )
    return customer_id


def _rental(
    store: Store,
    customer_id: int,
    checked_out_at: str,
    charges: list[tuple[str, int, str]],
) -> int:
    ends_at = (
        datetime.strptime(checked_out_at, "%Y-%m-%dT%H:%M:%SZ") + timedelta(days=2)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
        (customer_id, checked_out_at, ends_at, checked_out_at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation_id, checked_out_at, ends_at, ends_at, checked_out_at),
    )
    rental_id = int(cursor.lastrowid or 0)
    for kind, amount, created_at in charges:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, ?, ?, '', ?)",
            (rental_id, kind, amount, created_at),
        )
    return rental_id


def _payment(
    store: Store, customer_id: int, kind: str, amount: int, created_at: str, note: str = ""
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, NULL, ?, ?, ?, ?)",
        (customer_id, kind, amount, note, created_at),
    )


def _seed(store: Store) -> None:
    grow = _customer(store, "GROW-1")
    first = _rental(
        store, grow, "2025-12-01T09:00:00Z", [("rental", 10000, "2025-12-01T09:00:00Z")]
    )
    _payment(store, grow, "payment", 4000, "2025-12-02T09:00:00Z")
    _payment(store, grow, "deposit", 5000, "2025-12-01T09:00:00Z")
    _rental(store, grow, "2026-01-05T09:00:00Z", [("rental", 10000, "2026-01-05T09:00:00Z")])
    _payment(store, grow, "payment", 6000, "2026-01-06T09:00:00Z")
    _rental(
        store,
        grow,
        "2026-02-05T09:00:00Z",
        [("rental", 20000, "2026-02-05T09:00:00Z"), ("damage", -2000, "2026-02-07T09:00:00Z")],
    )
    _payment(store, grow, "payment", 10000, "2026-02-06T09:00:00Z")
    _payment(store, grow, "refund", 1000, "2026-02-08T09:00:00Z", "goodwill")
    _payment(store, grow, "refund", 2000, "2026-02-09T09:00:00Z", "Deposit refund returned")
    _rental(store, grow, "2026-03-05T09:00:00Z", [("rental", 30000, "2026-03-05T09:00:00Z")])
    _payment(store, grow, "writeoff", 3000, "2026-03-06T09:00:00Z")
    # After the window: invisible to value and cash.
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'other', 999999, '', '2026-04-02T09:00:00Z')",
        (first,),
    )
    _payment(store, grow, "payment", 888888, "2026-04-02T09:00:00Z")

    fade = _customer(store, "FADE-1")
    _rental(store, fade, "2025-12-01T09:00:00Z", [("rental", 30000, "2025-12-01T09:00:00Z")])
    _payment(store, fade, "payment", 30000, "2025-12-02T09:00:00Z")
    _rental(store, fade, "2026-01-05T09:00:00Z", [("rental", 30000, "2026-01-05T09:00:00Z")])
    _rental(store, fade, "2026-02-05T09:00:00Z", [("rental", 10000, "2026-02-05T09:00:00Z")])

    new = _customer(store, "NEW-1", registered_at="2026-02-10T09:00:00Z")
    _rental(store, new, "2026-02-15T09:00:00Z", [("rental", 5000, "2026-02-15T09:00:00Z")])
    _payment(store, new, "payment", 5000, "2026-02-16T09:00:00Z")
    _rental(store, new, "2026-03-15T09:00:00Z", [("rental", 5000, "2026-03-15T09:00:00Z")])

    negative = _customer(store, "NEG-1")
    _rental(
        store,
        negative,
        "2026-01-10T09:00:00Z",
        [("rental", 5000, "2026-01-10T09:00:00Z"), ("damage", -15000, "2026-01-12T09:00:00Z")],
    )

    never = _customer(store, "NEVER-1")
    _payment(store, never, "payment", 1000, "2026-01-20T09:00:00Z")

    _customer(store, "FUTURE-1", registered_at="2026-04-02T09:00:00Z")


def _by_code(report: dict) -> dict:
    return {row["customer_code"]: row for row in report["customers"]}


def test_lifetime_trend_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = lifetime_trend_report(store, START, END)
    assert audit_count(store) == before
    assert [row["customer_code"] for row in report["customers"]] == [
        "FADE-1",
        "GROW-1",
        "NEW-1",
        "NEVER-1",
        "NEG-1",
    ]
    rows = _by_code(report)

    grow = rows["GROW-1"]
    assert grow["rank"] == 2
    assert grow["opening"] == {
        "historical_value_cents": 10000,
        "gross_cents": 10000,
        "cash_collected_cents": 4000,
        "writeoff_cents": 0,
        "balance_cents": 6000,
        "deposit_cash_custody_cents": 5000,
        "rental_count": 1,
    }
    assert [month["increment_net_cents"] for month in grow["months"]] == [10000, 18000, 30000]
    assert [month["cumulative_historical_value_cents"] for month in grow["months"]] == [
        20000,
        38000,
        68000,
    ]
    assert [month["cumulative_cash_collected_cents"] for month in grow["months"]] == [
        10000,
        19000,
        19000,
    ]
    assert [month["cumulative_balance_cents"] for month in grow["months"]] == [
        10000,
        19000,
        46000,
    ]
    assert grow["closing"]["historical_value_cents"] == 68000
    assert grow["closing"]["gross_cents"] == 70000
    assert grow["closing"]["deposit_cash_custody_cents"] == 3000
    assert grow["closing"]["rental_count"] == 4
    assert grow["change_cents"] == 58000
    assert grow["growth_percent"] == 580.0
    assert grow["closing_share_percent"] == 49.28
    assert grow["direction"] == "improving"
    assert grow["slope_cents_per_month"] == 10000.0
    assert grow["mean_monthly_increment_cents"] == 19333.33
    assert grow["silent_streak_months"] == 0
    assert grow["months"][2]["cumulative_rank"] == 2
    assert grow["months"][2]["share_of_fleet_cumulative_percent"] == 49.28

    fade = rows["FADE-1"]
    assert fade["rank"] == 1
    assert [month["increment_net_cents"] for month in fade["months"]] == [30000, 10000, 0]
    assert fade["closing"]["historical_value_cents"] == 70000
    assert fade["closing"]["balance_cents"] == 40000
    assert fade["growth_percent"] == 133.33
    assert fade["direction"] == "declining"
    assert fade["slope_cents_per_month"] == -15000.0
    assert fade["silent_streak_months"] == 1
    assert fade["last_active_month"] == "2026-02"

    new = rows["NEW-1"]
    assert new["opening"]["historical_value_cents"] == 0
    assert new["growth_percent"] is None
    assert [month["registered"] for month in new["months"]] == [False, True, True]
    assert [month["new_rented_customer"] for month in new["months"]] == [False, True, False]
    assert new["months"][0]["cumulative_rank"] is None
    assert new["closing"]["historical_value_cents"] == 10000
    assert new["closing"]["balance_cents"] == 5000
    assert new["direction"] == "improving"
    assert new["slope_cents_per_month"] == 2500.0

    negative = rows["NEG-1"]
    assert negative["closing"]["historical_value_cents"] == -10000
    assert negative["direction"] == "insufficient_data"
    assert negative["silent_streak_months"] == 2

    never = rows["NEVER-1"]
    assert never["closing"]["historical_value_cents"] == 0
    assert never["closing"]["cash_collected_cents"] == 1000
    assert never["closing"]["balance_cents"] == -1000
    assert never["active_month_count"] == 0
    assert never["direction"] == "insufficient_data"

    fleet = report["fleet_months"]
    assert [month["increment_net_cents"] for month in fleet] == [30000, 33000, 35000]
    assert [month["cumulative_historical_value_cents"] for month in fleet] == [
        70000,
        103000,
        138000,
    ]
    assert [month["rented_customer_count"] for month in fleet] == [3, 4, 4]
    assert [month["active_customer_count"] for month in fleet] == [3, 3, 2]
    assert [month["new_rented_customer_count"] for month in fleet] == [1, 1, 0]
    assert fleet[2]["cumulative_cash_collected_cents"] == 55000
    assert fleet[2]["cumulative_balance_cents"] == 80000
    assert fleet[2]["cumulative_deposit_cash_custody_cents"] == 3000

    totals = report["totals"]
    assert totals["customer_count"] == 5
    assert totals["excluded_future_customer_count"] == 1
    assert totals["rented_customer_count"] == 4
    assert totals["active_customer_count"] == 4
    assert totals["new_rented_customer_count"] == 2
    assert totals["month_count"] == 3
    assert totals["opening_historical_value_cents"] == 40000
    assert totals["closing_historical_value_cents"] == 138000
    assert totals["change_cents"] == 98000
    assert totals["growth_percent"] == 245.0
    assert totals["opening_cash_collected_cents"] == 34000
    assert totals["closing_cash_collected_cents"] == 55000
    assert totals["opening_balance_cents"] == 6000
    assert totals["closing_balance_cents"] == 80000
    assert totals["closing_deposit_cash_custody_cents"] == 3000
    assert totals["closing_rental_count"] == 10
    assert totals["direction_counts"] == {
        "improving": 2,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 2,
    }
    # Opening plus increments equals closing, per customer and fleet.
    for row in report["customers"]:
        increments = sum(month["increment_net_cents"] for month in row["months"])
        assert (
            row["opening"]["historical_value_cents"] + increments
            == (row["closing"]["historical_value_cents"])
        )


def test_single_limit_and_rows(store: Store) -> None:
    _seed(store)
    single = customer_lifetime_trend(store, "GROW-1", START, END)
    assert single["customer"]["rank"] == 2
    assert single["totals"]["closing_historical_value_cents"] == 138000
    assert len(single["fleet_months"]) == 3

    limited = lifetime_trend_report(store, START, END, limit=2)
    assert [row["customer_code"] for row in limited["customers"]] == ["FADE-1", "GROW-1"]
    assert limited["truncated"] is True
    assert limited["totals"]["customer_count"] == 5

    rows = lifetime_trend_rows(lifetime_trend_report(store, START, END))
    assert len(rows) == 15
    grow_march = [
        row for row in rows if row["customer_code"] == "GROW-1" and row["month"] == "2026-03"
    ]
    assert grow_march[0]["cumulative_historical_value_cents"] == 68000
    assert grow_march[0]["rank"] == 2
    assert grow_march[0]["direction"] == "improving"
    with raises_code(ValidationError, "bad_report"):
        lifetime_trend_rows({"customers": [{"customer_code": "X-1"}]})
    with raises_code(NotFoundError, "customer_not_found"):
        customer_lifetime_trend(store, "FUTURE-1", START, END)
    with raises_code(NotFoundError, "customer_not_found"):
        lifetime_trend_report(store, START, END, customer_code="NOPE-1")


def test_partial_month_and_offset_equivalence(store: Store) -> None:
    _seed(store)
    report = lifetime_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [(month["month"], month["complete"]) for month in report["months"]] == [
        ("2026-01", False),
        ("2026-02", True),
        ("2026-03", False),
    ]
    # Opening now includes the 5 January hires; March stops mid-month.
    grow = _by_code(report)["GROW-1"]
    assert grow["opening"]["historical_value_cents"] == 20000
    assert [month["increment_net_cents"] for month in grow["months"]] == [0, 18000, 30000]
    offset = lifetime_trend_report(store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
    assert offset["starts_at"] == START
    assert offset["totals"]["closing_historical_value_cents"] == 138000


def test_empty_store(store: Store) -> None:
    report = lifetime_trend_report(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["closing_historical_value_cents"] == 0
    assert report["totals"]["growth_percent"] is None
    assert [month["cumulative_historical_value_cents"] for month in report["fleet_months"]] == [
        0,
        0,
        0,
    ]
    assert lifetime_trend_rows(report) == []


def test_validation(store: Store) -> None:
    _seed(store)
    with raises_code(ValidationError, "bad_window"):
        lifetime_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        lifetime_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        lifetime_trend_report(store, "2020-01-01T00:00:00Z", "2031-01-01T00:00:00Z")
    with raises_code(ValidationError, "bad_time"):
        lifetime_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        lifetime_trend_report(store, datetime(2026, 1, 1), END)
    offset_less = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2))).replace(
        tzinfo=timezone.utc
    )

    # A tzinfo whose utcoffset() is None is naive in effect.
    class _OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        lifetime_trend_report(store, offset_less.replace(tzinfo=_OffsetLess()), END)
    for bad_limit in (0, -1, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            lifetime_trend_report(store, START, END, limit=bad_limit)
    # Absurd digit counts are refused without rendering the value;
    # kept out of parametrize ids for the same reason.
    with raises_code(ValidationError, "bad_int"):
        lifetime_trend_report(store, START, END, limit=10**5000)


@pytest.mark.parametrize("limit", [1, 5, 1000])
def test_limit_bounds(store: Store, limit: int) -> None:
    _seed(store)
    report = lifetime_trend_report(store, START, END, limit=limit)
    assert report["customer_count"] == min(limit, 5)
