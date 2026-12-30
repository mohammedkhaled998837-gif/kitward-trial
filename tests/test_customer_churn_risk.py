"""Churn-risk scores from cadence and decline, exact to the cent."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import insert_customer, insert_payment, raises_code
from kitward.customer_churn_risk import (
    churn_risk_report,
    churn_risk_rows,
    customer_churn_risk,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _rental(
    store: Store,
    customer_id: int,
    checked_out_at: str,
    returned_at: str | None,
    charge_cents: int,
    *,
    kind: str = "rental",
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', ?, 0, ?)",
        (
            customer_id,
            checked_out_at,
            returned_at or "2026-07-08T09:00:00Z",
            charge_cents,
            checked_out_at,
        ),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (
            reservation_id,
            checked_out_at,
            returned_at or "2026-07-08T09:00:00Z",
            returned_at,
            "returned" if returned_at else "out",
            checked_out_at,
        ),
    )
    rental_id = int(cursor.lastrowid or 0)
    if charge_cents:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, ?, ?, '', ?)",
            (rental_id, kind, charge_cents, checked_out_at),
        )
    return rental_id


def _seed(store: Store) -> None:
    steady = insert_customer(store, "STEADY-1", name="Steady Hire")
    for checkout, returned in (
        ("2026-04-19T09:00:00Z", "2026-04-21T09:00:00Z"),
        ("2026-05-19T09:00:00Z", "2026-05-21T09:00:00Z"),
        ("2026-06-18T09:00:00Z", "2026-06-20T09:00:00Z"),
    ):
        rental = _rental(store, steady, checkout, returned, 10000)
        insert_payment(store, steady, rental, "payment", 10000, returned)

    fading = insert_customer(store, "FADING-1", name="Fading Hire")
    store.connection.execute(
        "UPDATE customers SET contact = 'fading@example.com' WHERE id = ?", (fading,)
    )
    last = 0
    for checkout, returned in (
        ("2026-01-12T09:00:00Z", "2026-01-14T09:00:00Z"),
        ("2026-02-11T09:00:00Z", "2026-02-13T09:00:00Z"),
        ("2026-03-13T09:00:00Z", "2026-03-15T09:00:00Z"),
    ):
        last = _rental(store, fading, checkout, returned, 10000)
    insert_payment(store, fading, last, "payment", 15000, "2026-03-20T09:00:00Z")
    # A deposit refund is custody, never settlement: balance stays.
    insert_payment(
        store, fading, last, "refund", 5000, "2026-03-21T09:00:00Z", note="deposit refund"
    )

    friction = insert_customer(store, "FRICTION-1")
    rental = _rental(store, friction, "2026-06-18T09:00:00Z", "2026-06-20T09:00:00Z", 10000)
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'damage', 10000, '', '2026-06-20T09:00:00Z')",
        (rental,),
    )
    insert_payment(store, friction, rental, "payment", 20000, "2026-06-21T09:00:00Z")

    engaged = insert_customer(store, "ENGAGED-1")
    old = _rental(store, engaged, "2025-10-30T09:00:00Z", "2025-11-01T09:00:00Z", 7000)
    out = _rental(store, engaged, "2026-06-01T09:00:00Z", None, 9000)
    insert_payment(store, engaged, old, "payment", 7000, "2025-11-02T09:00:00Z")
    insert_payment(store, engaged, out, "payment", 9000, "2026-06-02T09:00:00Z")

    insert_customer(store, "NEVER-1")
    future = insert_customer(store, "FUTURE-1")
    store.connection.execute(
        "UPDATE customers SET created_at = '2026-08-01T09:00:00Z' WHERE id = ?", (future,)
    )


def _by_code(report: dict[str, object]) -> dict[str, dict[str, object]]:
    customers = report["customers"]
    assert isinstance(customers, list)
    return {str(row["customer_code"]): row for row in customers}


def test_scores_bands_and_value_at_risk_are_exact(store: Store) -> None:
    _seed(store)
    report = churn_risk_report(store, as_of=AS_OF)
    rows = _by_code(report)

    fading = rows["FADING-1"]
    assert fading["rank"] == 1
    assert fading["band"] == "critical"
    assert fading["risk_score"] == 85.0
    assert fading["components"] == {
        "recency": 40.0,
        "frequency_decline": 20.0,
        "spend_decline": 15.0,
        "friction": 0.0,
        "balance_pressure": 5.0,
        "engagement_gap": 5.0,
    }
    assert fading["recency_days"] == 108
    assert fading["median_gap_days"] == 30.0
    assert fading["cadence_basis"] == "median"
    assert fading["overdue_ratio"] == 3.6
    assert fading["completed_recent_window"] == 0
    assert fading["completed_prior_window"] == 3
    assert fading["spend_recent_cents"] == 0
    assert fading["spend_prior_cents"] == 30000
    assert fading["balance_cents"] == 15000
    assert fading["spend_trailing_365_cents"] == 30000
    assert fading["value_at_risk_cents"] == 25500
    assert fading["reasons"] == [
        "overdue_vs_cadence",
        "frequency_decline",
        "spend_decline",
        "balance_outstanding",
        "no_engagement",
    ]

    friction = rows["FRICTION-1"]
    assert friction["band"] == "watch"
    assert friction["risk_score"] == 16.63
    assert friction["cadence_basis"] == "window_fallback"
    assert friction["median_gap_days"] is None
    assert friction["overdue_ratio"] == 0.12
    components = friction["components"]
    assert isinstance(components, dict)
    assert components["friction"] == 10.0
    assert components["recency"] == 1.63
    assert friction["value_at_risk_cents"] == 3326
    assert "friction_heavy" in friction["reasons"]  # type: ignore[operator]

    steady = rows["STEADY-1"]
    assert steady["band"] == "low"
    assert steady["risk_score"] == 9.89
    assert steady["balance_cents"] == 0
    assert steady["value_at_risk_cents"] == 2967

    engaged = rows["ENGAGED-1"]
    assert engaged["band"] == "low"
    assert engaged["risk_score"] == 0.0
    assert engaged["rentals_out"] == 1
    assert engaged["reasons"] == ["currently_out"]

    never = rows["NEVER-1"]
    assert never["band"] == "unrated"
    assert never["risk_score"] is None
    assert never["rank"] is None
    assert "FUTURE-1" not in rows

    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 5
    assert totals["rated_count"] == 4
    assert totals["unrated_count"] == 1
    assert totals["excluded_not_registered_count"] == 1
    assert totals["band_counts"] == {
        "critical": 1,
        "high": 0,
        "elevated": 0,
        "watch": 1,
        "low": 2,
        "unrated": 1,
    }
    assert totals["average_score"] == 27.88
    assert totals["median_score"] == 13.26
    assert totals["spend_trailing_365_cents"] == 96000
    assert totals["value_at_risk_cents"] == 31793
    assert totals["watchlist_count"] == 1
    assert totals["watchlist_value_at_risk_cents"] == 25500

    watchlist = report["watchlist"]
    assert isinstance(watchlist, list)
    assert [entry["customer_code"] for entry in watchlist] == ["FADING-1"]
    assert watchlist[0]["contact"] == "fading@example.com"

    customers = report["customers"]
    assert isinstance(customers, list)
    assert [row["customer_code"] for row in customers] == [
        "FADING-1",
        "FRICTION-1",
        "STEADY-1",
        "ENGAGED-1",
        "NEVER-1",
    ]


def test_limit_caps_list_only_and_rows_flatten(store: Store) -> None:
    _seed(store)
    report = churn_risk_report(store, as_of=AS_OF, limit=2)
    customers = report["customers"]
    assert isinstance(customers, list)
    assert [row["customer_code"] for row in customers] == ["FADING-1", "FRICTION-1"]
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["rated_count"] == 4
    assert totals["value_at_risk_cents"] == 31793

    rows = churn_risk_rows(churn_risk_report(store, as_of=AS_OF))
    assert rows[0]["customer_code"] == "FADING-1"
    assert rows[0]["risk_score"] == 85.0
    assert rows[-1]["band"] == "unrated"
    with raises_code(ValidationError, "bad_report"):
        churn_risk_rows({"customers": [{"customer_code": "X-1"}]})
    with raises_code(ValidationError, "bad_report"):
        churn_risk_rows({})


def test_single_customer_keeps_rank_and_refuses_unknown(store: Store) -> None:
    _seed(store)
    single = customer_churn_risk(store, "FRICTION-1", as_of=AS_OF)
    assert single["rank"] == 2
    assert single["risk_score"] == 16.63
    assert single["as_of"] == AS_OF
    with raises_code(NotFoundError, "customer_not_found"):
        customer_churn_risk(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        customer_churn_risk(store, "FUTURE-1", as_of=AS_OF)


def test_offset_text_and_read_only(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = churn_risk_report(store, as_of="2026-07-01T11:00:00+02:00")
    assert report["as_of"] == AS_OF
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after


def test_empty_store(store: Store) -> None:
    report = churn_risk_report(store, as_of=AS_OF)
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 0
    assert totals["average_score"] is None
    assert totals["median_score"] is None
    assert totals["value_at_risk_cents"] == 0
    assert report["customers"] == []
    assert report["watchlist"] == []


def test_validation_matrix(store: Store) -> None:
    for kwargs in (
        {"window_days": 6},
        {"window_days": 366},
        {"window_days": True},
        {"window_days": 10**5000},
        {"limit": 0},
        {"limit": 1001},
        {"limit": 10**5000},
    ):
        with raises_code(ValidationError, "bad_int"):
            churn_risk_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]
    for bad_as_of in (
        "2026-07-01T09:00:00.500Z",
        "2026-07-01T09:00:00",
        datetime(2026, 7, 1, 9, 0),
        datetime(2026, 7, 1, 9, 0, 0, 500, tzinfo=timezone.utc),
    ):
        with raises_code(ValidationError, "bad_time"):
            churn_risk_report(store, as_of=bad_as_of)  # type: ignore[arg-type]

    class _OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        churn_risk_report(store, as_of=datetime(2026, 7, 1, 9, 0, tzinfo=_OffsetLess()))
    with pytest.raises(ValidationError):
        customer_churn_risk(store, "bad code!", as_of=AS_OF)
