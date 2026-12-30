"""Working capital trend: exact monthly snapshots and flow identity."""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo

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
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.working_capital import working_capital_report
from kitward.working_capital_trend import (
    working_capital_trend_report,
    working_capital_trend_rows,
)

AS_OF = "2026-06-30T23:59:59Z"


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
        checked_out_at="2026-04-01T09:00:00Z",
        due_at="2026-04-03T09:00:00Z",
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
        cust2,
        [asset],
        checked_out_at="2026-06-15T09:00:00Z",
        due_at="2026-06-16T09:00:00Z",
        deposit_held_cents=10000,
    )
    # April: bill 100000, collect 40000, take a 50000 deposit.
    insert_charge(store, 1, "rental", 100000, "2026-04-03T09:00:00Z")
    insert_payment(store, cust1, 1, "deposit", 50000, "2026-04-01T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 40000, "2026-04-10T09:00:00Z")
    # May: a 10000 credit, CUST-2 overpays then is refunded 5000,
    # and 20000 of the deposit goes back.
    insert_charge(store, 1, "damage", -10000, "2026-05-04T09:00:00Z")
    insert_charge(store, 2, "rental", 30000, "2026-05-03T09:00:00Z")
    insert_payment(store, cust2, 2, "payment", 45000, "2026-05-10T09:00:00Z")
    insert_payment(store, cust2, 2, "refund", 5000, "2026-05-12T09:00:00Z")
    insert_payment(
        store,
        cust1,
        1,
        "refund",
        20000,
        "2026-05-20T09:00:00Z",
        note="Deposit refund partial",
    )
    # June: bill and part-collect 20000; a 10000 deposit is
    # over-refunded by 3000.
    insert_charge(store, 1, "rental", 20000, "2026-06-03T09:00:00Z")
    insert_payment(store, cust1, 1, "payment", 10000, "2026-06-10T09:00:00Z")
    insert_payment(
        store,
        cust2,
        3,
        "refund",
        13000,
        "2026-06-17T09:00:00Z",
        note="deposit refund",
    )
    # After as_of: invisible to every month.
    insert_charge(store, 1, "rental", 77777, "2026-07-02T09:00:00Z")


def test_trend_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = working_capital_trend_report(store, as_of=AS_OF, months=3)
    assert audit_count(store) == before
    assert report["opening_as_of"] == "2026-03-31T23:59:59Z"
    points = report["points"]
    assert [point["month"] for point in points] == ["2026-04", "2026-05", "2026-06"]
    assert all(point["complete"] for point in points)

    april, may, june = points
    assert april["opening_net_working_capital_cents"] == 0
    assert april["receivables_cents"] == 60000
    assert april["deposit_custody_held_cents"] == 50000
    assert april["current_assets_cents"] == 60000
    assert april["current_liabilities_cents"] == 50000
    assert april["net_working_capital_cents"] == 10000
    assert april["current_ratio"] == 1.2
    assert april["band"] == "adequate"
    assert april["billed_net_cents"] == 100000
    assert april["settlements_cents"] == 40000
    assert april["deposits_taken_cents"] == 50000
    assert april["change_cents"] == 10000
    assert april["change_percent"] is None
    assert april["collection_percent"] == 40.0
    assert april["receivables_days"] == 18.0
    assert april["period_days"] == 30.0

    assert may["receivables_cents"] == 50000
    assert may["customer_credit_cents"] == 10000
    assert may["deposit_custody_held_cents"] == 30000
    assert may["net_working_capital_cents"] == 10000
    assert may["current_ratio"] == 1.25
    assert may["billed_gross_cents"] == 30000
    assert may["billed_credits_cents"] == 10000
    assert may["billed_net_cents"] == 20000
    assert may["cash_payments_cents"] == 45000
    assert may["ordinary_refunds_cents"] == 5000
    assert may["settlements_cents"] == 40000
    assert may["deposit_refunds_cents"] == 20000
    assert may["change_cents"] == 0
    assert may["change_percent"] == 0.0
    assert may["collection_percent"] == 225.0
    assert may["receivables_days"] == 77.5

    assert june["receivables_cents"] == 60000
    assert june["deposit_over_refunded_cents"] == 3000
    assert june["current_assets_cents"] == 63000
    assert june["current_liabilities_cents"] == 40000
    assert june["net_working_capital_cents"] == 23000
    assert june["current_ratio"] == 1.58
    assert june["band"] == "strong"
    assert june["change_cents"] == 13000
    assert june["change_percent"] == 130.0
    assert june["receivables_change_cents"] == 10000
    assert june["custody_change_cents"] == -3000
    assert june["collection_percent"] == 50.0
    assert june["receivables_days"] == 90.0
    assert june["moving_average_3m_cents"] == 14333.33
    assert june["receivables_moving_average_3m_cents"] == 56666.67

    # The flow identity explains every month to the cent.
    for point in points:
        assert point["explained_change_cents"] == point["change_cents"]
        assert point["unexplained_cents"] == 0
    # Closing June reconciles with the headline snapshot.
    snapshot = working_capital_report(store, as_of=AS_OF)["totals"]
    assert june["net_working_capital_cents"] == snapshot["net_working_capital_cents"]
    assert june["receivables_cents"] == snapshot["receivables_cents"]

    totals = report["totals"]
    assert totals["month_count"] == 3
    assert totals["complete_month_count"] == 3
    assert totals["opening_net_working_capital_cents"] == 0
    assert totals["closing_net_working_capital_cents"] == 23000
    assert totals["total_change_cents"] == 23000
    assert totals["total_change_percent"] is None
    assert totals["average_monthly_change_cents"] == 7666.67
    assert totals["slope_cents_per_month"] == 6500.0
    assert totals["direction"] == "improving"
    assert totals["best_month"] == "2026-06"
    assert totals["best_change_cents"] == 13000
    assert totals["worst_month"] == "2026-05"
    assert totals["worst_change_cents"] == 0
    assert totals["peak_month"] == "2026-06"
    assert totals["trough_month"] == "2026-04"
    assert totals["trough_net_working_capital_cents"] == 10000
    assert totals["positive_change_months"] == 2
    assert totals["flat_months"] == 1
    assert totals["longest_positive_streak"] == 1
    assert totals["billed_net_cents"] == 140000
    assert totals["cash_payments_cents"] == 95000
    assert totals["settlements_cents"] == 90000
    assert totals["deposits_taken_cents"] == 60000
    assert totals["deposit_refunds_cents"] == 33000
    assert totals["unexplained_cents"] == 0
    assert totals["closing_band"] == "strong"


def test_partial_month_past_and_limit(store: Store) -> None:
    _seed(store)
    partial = working_capital_trend_report(store, as_of="2026-07-15T12:00:00Z", months=1)
    point = partial["points"][0]
    assert point["month"] == "2026-07"
    assert point["complete"] is False
    assert point["opening_net_working_capital_cents"] == 23000
    # The 2026-07-02 charge falls inside the partial month.
    assert point["billed_net_cents"] == 77777
    assert point["net_working_capital_cents"] == 100777
    assert point["change_cents"] == 77777
    assert point["unexplained_cents"] == 0

    past = working_capital_trend_report(store, as_of="2026-05-31T23:59:59Z", months=2)
    assert [entry["month"] for entry in past["points"]] == ["2026-04", "2026-05"]
    assert past["totals"]["closing_net_working_capital_cents"] == 10000

    limited = working_capital_trend_report(store, as_of=AS_OF, months=3, limit=1)
    assert [entry["month"] for entry in limited["points"]] == ["2026-06"]
    assert limited["point_count"] == 3
    assert limited["totals"]["month_count"] == 3
    assert limited["totals"]["total_change_cents"] == 23000

    rows = working_capital_trend_rows(working_capital_trend_report(store, as_of=AS_OF, months=3))
    assert [row["month"] for row in rows] == ["2026-04", "2026-05", "2026-06"]
    assert sum(row["change_cents"] for row in rows) == 23000
    with raises_code(ValidationError, "bad_report"):
        working_capital_trend_rows({"points": [{"month": "2026-04"}]})
    with raises_code(ValidationError, "bad_report"):
        working_capital_trend_rows({})

    offset = working_capital_trend_report(store, as_of="2026-07-01T02:59:59+03:00", months=3)
    assert offset["as_of"] == AS_OF
    assert offset["totals"] == working_capital_trend_report(store, as_of=AS_OF, months=3)["totals"]


def test_empty_store(store: Store) -> None:
    report = working_capital_trend_report(store, as_of=AS_OF, months=3)
    totals = report["totals"]
    assert totals["closing_net_working_capital_cents"] == 0
    assert totals["total_change_cents"] == 0
    assert totals["slope_cents_per_month"] == 0.0
    assert totals["direction"] == "stable"
    assert totals["closing_current_ratio"] is None
    assert totals["closing_band"] == "unrated"
    assert all(point["receivables_days"] is None for point in report["points"])
    assert all(point["collection_percent"] is None for point in report["points"])


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"months": 0},
        {"months": 37},
        {"months": True},
        {"limit": 0},
        {"limit": 1001},
    ],
)
def test_validation_matrix(store: Store, kwargs: dict[str, object]) -> None:
    with raises_code(ValidationError, "bad_int"):
        working_capital_trend_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]


def test_absurd_and_fractional_inputs(store: Store) -> None:
    with raises_code(ValidationError, "bad_int"):
        working_capital_trend_report(store, as_of=AS_OF, limit=10**5000)
    with raises_code(ValidationError, "bad_time"):
        working_capital_trend_report(store, as_of="2026-06-30T23:59:59.500Z")
    with raises_code(ValidationError, "bad_time"):
        working_capital_trend_report(store, as_of="2026-06-30T23:59:59")
    with raises_code(ValidationError, "bad_time"):
        working_capital_trend_report(
            store, as_of=datetime(2026, 6, 30, 23, 59, 59, tzinfo=_OffsetLess())
        )
