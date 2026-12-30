"""Payment-risk scores from FIFO arrears, exact to the cent."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import insert_charge, insert_customer, insert_payment, raises_code
from kitward.customer_payment_risk import (
    customer_payment_risk,
    payment_risk_report,
    payment_risk_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _rental(store: Store, customer_id: int, checked_out_at: str, charge_cents: int) -> int:
    start = datetime.fromisoformat(checked_out_at.replace("Z", "+00:00"))
    ends_at = (start + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', ?, 0, ?)",
        (customer_id, checked_out_at, ends_at, charge_cents, checked_out_at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation_id, checked_out_at, checked_out_at, checked_out_at, checked_out_at),
    )
    rental_id = int(cursor.lastrowid or 0)
    if charge_cents:
        insert_charge(store, rental_id, "rental", charge_cents, checked_out_at)
    return rental_id


def _seed(store: Store) -> None:
    prompt = insert_customer(store, "PROMPT-1", name="Prompt Hire")
    rental = _rental(store, prompt, "2026-06-01T09:00:00Z", 10000)
    insert_payment(store, prompt, rental, "payment", 10000, "2026-06-11T09:00:00Z")

    slow = insert_customer(store, "SLOW-1", name="Slow Hire", credit_limit_cents=20000)
    store.connection.execute(
        "UPDATE customers SET contact = 'slow@example.com' WHERE id = ?", (slow,)
    )
    first = _rental(store, slow, "2026-01-02T09:00:00Z", 20000)
    # Sixty days later: outside the 30-day settlement window, and
    # FIFO leaves the oldest lot partly open.
    insert_payment(store, slow, first, "payment", 5000, "2026-03-03T09:00:00Z")
    _rental(store, slow, "2026-06-01T09:00:00Z", 10000)

    written = insert_customer(store, "WRITEOFF-1")
    rental = _rental(store, written, "2026-04-01T09:00:00Z", 20000)
    insert_payment(store, written, rental, "payment", 15000, "2026-04-21T09:00:00Z")
    insert_payment(store, written, rental, "writeoff", 5000, "2026-05-01T09:00:00Z")

    refunded = insert_customer(store, "REFUND-1")
    rental = _rental(store, refunded, "2026-05-01T09:00:00Z", 10000)
    insert_payment(store, refunded, rental, "deposit", 50000, "2026-05-01T09:00:00Z")
    insert_payment(store, refunded, rental, "payment", 10000, "2026-05-11T09:00:00Z")
    # An ordinary refund reopens the lot; the deposit refund is
    # custody and never touches settlement.
    insert_payment(store, refunded, rental, "refund", 4000, "2026-06-01T09:00:00Z")
    insert_payment(
        store,
        refunded,
        rental,
        "refund",
        50000,
        "2026-06-02T09:00:00Z",
        note="deposit refund",
    )

    insert_customer(store, "NEVER-1")
    future = insert_customer(store, "FUTURE-1")
    store.connection.execute(
        "UPDATE customers SET created_at = '2026-08-01T09:00:00Z' WHERE id = ?",
        (future,),
    )


def _by_code(report: dict[str, object]) -> dict[str, dict[str, object]]:
    customers = report["customers"]
    assert isinstance(customers, list)
    return {str(row["customer_code"]): row for row in customers}


def test_scores_bands_and_expected_loss_are_exact(store: Store) -> None:
    _seed(store)
    report = payment_risk_report(store, as_of=AS_OF)
    rows = _by_code(report)

    slow = rows["SLOW-1"]
    assert slow["rank"] == 1
    assert slow["band"] == "critical"
    assert slow["risk_score"] == 85.0
    assert slow["components"] == {
        "arrears_age": 30.0,
        "exposure": 25.0,
        "settlement_speed": 20.0,
        "writeoff_history": 0.0,
        "overdue_share": 10.0,
    }
    assert slow["balance_cents"] == 25000
    assert slow["open_cents"] == 25000
    assert slow["unallocated_cents"] == 0
    assert slow["oldest_open_at"] == "2026-01-02T09:00:00Z"
    assert slow["oldest_age_days"] == 180
    assert slow["aging_buckets_cents"] == {
        "current_0_30": 10000,
        "days_31_60": 0,
        "days_61_90": 0,
        "over_90": 15000,
    }
    assert slow["overdue_cents"] == 15000
    assert slow["paid_within_30_cents"] == 0
    assert slow["paid_within_30_percent"] == 0.0
    assert slow["credit_utilization_percent"] == 125.0
    assert slow["expected_loss_cents"] == 21250
    assert slow["reasons"] == [
        "arrears_over_90",
        "over_credit_limit",
        "slow_settlement",
        "balance_outstanding",
    ]

    refunded = rows["REFUND-1"]
    assert refunded["rank"] == 2
    assert refunded["band"] == "elevated"
    assert refunded["risk_score"] == 46.33
    assert refunded["components"] == {
        "arrears_age": 20.33,
        "exposure": 10.0,
        "settlement_speed": 8.0,
        "writeoff_history": 0.0,
        "overdue_share": 8.0,
    }
    assert refunded["balance_cents"] == 4000
    assert refunded["open_cents"] == 4000
    assert refunded["oldest_age_days"] == 61
    assert refunded["paid_within_30_percent"] == 60.0
    assert refunded["deposit_custody_cents"] == 0
    assert refunded["expected_loss_cents"] == 1853

    written = rows["WRITEOFF-1"]
    assert written["band"] == "watch"
    assert written["risk_score"] == 20.0
    assert written["balance_cents"] == 0
    assert written["paid_within_30_percent"] == 75.0
    assert written["expected_loss_cents"] == 0
    assert written["reasons"] == ["writeoffs_present"]

    prompt = rows["PROMPT-1"]
    assert prompt["band"] == "low"
    assert prompt["risk_score"] == 0.0
    assert prompt["reasons"] == []

    never = rows["NEVER-1"]
    assert never["band"] == "unrated"
    assert never["risk_score"] is None
    assert never["rank"] is None
    assert "FUTURE-1" not in rows

    # The FIFO identity holds for every customer.
    for row in rows.values():
        assert int(row["open_cents"]) - int(row["unallocated_cents"]) == int(row["balance_cents"])

    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 5
    assert totals["rated_count"] == 4
    assert totals["unrated_count"] == 1
    assert totals["excluded_not_registered_count"] == 1
    assert totals["band_counts"] == {
        "critical": 1,
        "high": 0,
        "elevated": 1,
        "watch": 1,
        "low": 1,
        "unrated": 1,
    }
    assert totals["average_score"] == 37.83
    assert totals["median_score"] == 33.17
    assert totals["gross_billed_cents"] == 70000
    assert totals["balance_owed_cents"] == 29000
    assert totals["overdue_cents"] == 19000
    assert totals["writeoff_cents"] == 5000
    assert totals["expected_loss_cents"] == 23103
    assert totals["watchlist_count"] == 1
    assert totals["watchlist_expected_loss_cents"] == 21250

    watchlist = report["watchlist"]
    assert isinstance(watchlist, list)
    assert [entry["customer_code"] for entry in watchlist] == ["SLOW-1"]
    assert watchlist[0]["contact"] == "slow@example.com"

    customers = report["customers"]
    assert isinstance(customers, list)
    assert [row["customer_code"] for row in customers] == [
        "SLOW-1",
        "REFUND-1",
        "WRITEOFF-1",
        "PROMPT-1",
        "NEVER-1",
    ]


def test_prepayment_credit_and_excess_refund_replay_exactly(store: Store) -> None:
    prepaid = insert_customer(store, "PREPAY-1")
    rental = _rental(store, prepaid, "2026-01-05T09:00:00Z", 0)
    insert_payment(store, prepaid, rental, "payment", 8000, "2026-01-10T09:00:00Z")
    insert_charge(store, rental, "rental", 10000, "2026-01-20T09:00:00Z")

    credited = insert_customer(store, "CREDIT-1")
    rental = _rental(store, credited, "2026-01-05T09:00:00Z", 10000)
    insert_charge(store, rental, "damage", -3000, "2026-01-06T09:00:00Z")
    insert_payment(store, credited, rental, "payment", 7000, "2026-01-07T09:00:00Z")

    excess = insert_customer(store, "EXCESS-1")
    rental = _rental(store, excess, "2026-01-05T09:00:00Z", 10000)
    insert_payment(store, excess, rental, "payment", 10000, "2026-01-06T09:00:00Z")
    insert_payment(store, excess, rental, "refund", 13000, "2026-01-07T09:00:00Z")

    rows = _by_code(payment_risk_report(store, as_of="2026-04-05T09:00:00Z"))

    prepay = rows["PREPAY-1"]
    # Prepayment counts as paid in time; the open remainder is
    # 75 days old at the evaluation instant.
    assert prepay["paid_within_30_cents"] == 8000
    assert prepay["balance_cents"] == 2000
    assert prepay["oldest_age_days"] == 75
    assert prepay["risk_score"] == 38.0

    credit = rows["CREDIT-1"]
    assert credit["net_billed_cents"] == 7000
    assert credit["balance_cents"] == 0
    assert credit["paid_within_30_cents"] == 7000
    assert credit["risk_score"] == 6.0

    over = rows["EXCESS-1"]
    # The refund reopens the charge and the excess over cash
    # received opens a synthetic lot; nothing is clamped.
    assert over["balance_cents"] == 13000
    assert over["open_cents"] == 13000
    assert over["open_lot_count"] == 2
    assert over["paid_within_30_cents"] == 0
    assert over["risk_score"] == 85.0
    for row in rows.values():
        assert int(row["open_cents"]) - int(row["unallocated_cents"]) == int(row["balance_cents"])


def test_limit_caps_list_only_and_rows_flatten(store: Store) -> None:
    _seed(store)
    report = payment_risk_report(store, as_of=AS_OF, limit=2)
    customers = report["customers"]
    assert isinstance(customers, list)
    assert [row["customer_code"] for row in customers] == ["SLOW-1", "REFUND-1"]
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["rated_count"] == 4
    assert totals["expected_loss_cents"] == 23103

    rows = payment_risk_rows(payment_risk_report(store, as_of=AS_OF))
    assert rows[0]["customer_code"] == "SLOW-1"
    assert rows[0]["risk_score"] == 85.0
    assert rows[-1]["band"] == "unrated"
    with raises_code(ValidationError, "bad_report"):
        payment_risk_rows({"customers": [{"customer_code": "X-1"}]})
    with raises_code(ValidationError, "bad_report"):
        payment_risk_rows({})


def test_single_customer_keeps_rank_and_refuses_unknown(store: Store) -> None:
    _seed(store)
    single = customer_payment_risk(store, "REFUND-1", as_of=AS_OF)
    assert single["rank"] == 2
    assert single["risk_score"] == 46.33
    assert single["as_of"] == AS_OF
    with raises_code(NotFoundError, "customer_not_found"):
        customer_payment_risk(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        customer_payment_risk(store, "FUTURE-1", as_of=AS_OF)


def test_offset_text_and_read_only(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = payment_risk_report(store, as_of="2026-07-01T11:00:00+02:00")
    assert report["as_of"] == AS_OF
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert before["n"] == after["n"]


def test_empty_store(store: Store) -> None:
    report = payment_risk_report(store, as_of=AS_OF)
    assert report["customers"] == []
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["average_score"] is None
    assert totals["median_score"] is None
    assert totals["expected_loss_cents"] == 0


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


@pytest.mark.parametrize("limit", [0, -1, 1001, True])
def test_absurd_limits_refused_unrendered(store: Store, limit: int) -> None:
    with raises_code(ValidationError, "bad_int"):
        payment_risk_report(store, as_of=AS_OF, limit=limit)
    # Kept out of the parametrize ids: rendering it would crash.
    with raises_code(ValidationError, "bad_int"):
        payment_risk_report(store, as_of=AS_OF, limit=10**5000)


@pytest.mark.parametrize(
    "as_of",
    [
        "2026-07-01T09:00:00.500Z",
        "not-a-time",
        datetime(2026, 7, 1, 9, 0),
        datetime(2026, 7, 1, 9, 0, tzinfo=_OffsetLess()),
        datetime(2026, 7, 1, 9, 0, 0, 500000, tzinfo=timezone.utc),
    ],
)
def test_bad_instants_refused(store: Store, as_of: object) -> None:
    with raises_code(ValidationError, "bad_time"):
        payment_risk_report(store, as_of=as_of)  # type: ignore[arg-type]
