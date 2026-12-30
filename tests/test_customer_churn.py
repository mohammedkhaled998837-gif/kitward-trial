"""Churn bands from rental recency, exact at the boundaries."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import insert_customer, raises_code
from kitward.customer_churn import churn_report, churn_rows, customer_churn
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
    charge_created_at: str | None = None,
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
            "VALUES (?, 'rental', ?, '', ?)",
            (rental_id, charge_cents, charge_created_at or checked_out_at),
        )
    return rental_id


def _booking(store: Store, customer_id: int, starts_at: str, status: str) -> None:
    store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, '2026-07-20T09:00:00Z', ?, 10000, 0, "
        "'2026-06-01T09:00:00Z')",
        (customer_id, starts_at, status),
    )


def _seed(store: Store) -> None:
    active = insert_customer(store, "ACTIVE-1", name="Active Hire")
    first = _rental(store, active, "2026-04-19T09:00:00Z", "2026-04-21T09:00:00Z", 10000)
    _rental(store, active, "2026-05-19T09:00:00Z", "2026-05-21T09:00:00Z", 10000)
    _rental(store, active, "2026-06-18T09:00:00Z", "2026-06-20T09:00:00Z", 10000)
    # Recorded after the evaluation instant: invisible to spend.
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'other', 999999, '', '2026-07-02T09:00:00Z')",
        (first,),
    )

    recent = insert_customer(store, "RECENT-EDGE")
    _rental(store, recent, "2026-03-31T09:00:00Z", "2026-04-02T09:00:01Z", 6000)

    edge_risk = insert_customer(store, "EDGE-RISK")
    _rental(store, edge_risk, "2026-03-31T09:00:00Z", "2026-04-02T09:00:00Z", 10000)

    risk = insert_customer(store, "RISK-1", name="Fading Hire")
    store.connection.execute(
        "UPDATE customers SET contact = 'risk@example.com' WHERE id = ?", (risk,)
    )
    _rental(store, risk, "2026-01-12T09:00:00Z", "2026-01-14T09:00:00Z", 10000)
    _rental(store, risk, "2026-02-11T09:00:00Z", "2026-02-13T09:00:00Z", 10000)
    _rental(store, risk, "2026-03-13T09:00:00Z", "2026-03-15T09:00:00Z", 10000)

    blocked = insert_customer(store, "BLOCKED-1", blocked=1)
    _rental(store, blocked, "2026-01-30T09:00:00Z", "2026-02-01T09:00:00Z", 40000)

    edge_churn = insert_customer(store, "EDGE-CHURN")
    _rental(store, edge_churn, "2025-12-31T09:00:00Z", "2026-01-02T09:00:00Z", 5000)

    churned = insert_customer(store, "CHURN-1", name="Gone Hire")
    _rental(store, churned, "2025-10-30T09:00:00Z", "2025-11-01T09:00:00Z", 100000)
    _rental(store, churned, "2025-11-29T09:00:00Z", "2025-12-01T09:00:00Z", 100000)

    out = insert_customer(store, "OUT-1")
    _rental(store, out, "2024-12-30T09:00:00Z", "2025-01-01T09:00:00Z", 7000)
    _rental(store, out, "2026-06-01T09:00:00Z", None, 9000)

    booked = insert_customer(store, "BOOKED-1")
    _booking(store, booked, "2026-07-10T09:00:00Z", "confirmed")
    _booking(store, booked, "2026-07-12T09:00:00Z", "draft")

    never = insert_customer(store, "NEVER-1")
    _booking(store, never, "2026-07-10T09:00:00Z", "draft")
    _booking(store, never, "2026-07-11T09:00:00Z", "cancelled")


def _by_code(report: dict[str, object]) -> dict[str, dict[str, object]]:
    customers = report["customers"]
    assert isinstance(customers, list)
    return {str(row["customer_code"]): row for row in customers}


def test_bands_boundaries_and_totals_are_exact(store: Store) -> None:
    _seed(store)
    report = churn_report(store, as_of=AS_OF)
    rows = _by_code(report)

    assert report["as_of"] == AS_OF
    assert rows["ACTIVE-1"]["status"] == "active"
    assert rows["ACTIVE-1"]["recency_days"] == 11
    assert rows["ACTIVE-1"]["median_gap_days"] == 30.0
    assert rows["ACTIVE-1"]["overdue_ratio"] == 0.37
    assert rows["ACTIVE-1"]["completed_recent_window"] == 3
    assert rows["ACTIVE-1"]["completed_prior_window"] == 0
    assert rows["ACTIVE-1"]["spend_cents"] == 30000

    # One second inside the at-risk boundary is still active; exactly
    # on it is at risk; exactly on the churn boundary is churned.
    assert rows["RECENT-EDGE"]["status"] == "active"
    assert rows["RECENT-EDGE"]["recency_seconds"] == 90 * 86400 - 1
    assert rows["RECENT-EDGE"]["recency_days"] == 89
    assert rows["EDGE-RISK"]["status"] == "at_risk"
    assert rows["EDGE-RISK"]["recency_days"] == 90
    assert rows["EDGE-RISK"]["completed_recent_window"] == 0
    assert rows["EDGE-RISK"]["completed_prior_window"] == 1
    assert rows["EDGE-CHURN"]["status"] == "churned"
    assert rows["EDGE-CHURN"]["recency_days"] == 180

    risk = rows["RISK-1"]
    assert risk["status"] == "at_risk"
    assert risk["recency_days"] == 108
    assert risk["median_gap_days"] == 30.0
    assert risk["overdue_ratio"] == 3.6
    assert risk["completed_recent_window"] == 0
    assert risk["completed_prior_window"] == 3
    assert risk["reasons"] == ["recency_at_risk", "overdue_vs_typical_gap", "declining_frequency"]

    assert rows["BLOCKED-1"]["status"] == "at_risk"
    assert rows["BLOCKED-1"]["recency_days"] == 150
    assert rows["BLOCKED-1"]["reasons"][-1] == "blocked"

    churned = rows["CHURN-1"]
    assert churned["status"] == "churned"
    assert churned["recency_days"] == 212
    assert churned["overdue_ratio"] == 7.07
    assert churned["spend_cents"] == 200000

    # Engagement overrides recency; drafts and cancellations do not.
    assert rows["OUT-1"]["status"] == "active"
    assert rows["OUT-1"]["reasons"] == ["currently_out"]
    assert rows["OUT-1"]["rentals_out"] == 1
    assert rows["OUT-1"]["spend_cents"] == 16000
    assert rows["BOOKED-1"]["status"] == "active"
    assert rows["BOOKED-1"]["reasons"] == ["upcoming_booking"]
    assert rows["BOOKED-1"]["upcoming_bookings"] == 1
    assert rows["BOOKED-1"]["next_booking_at"] == "2026-07-10T09:00:00Z"
    assert rows["NEVER-1"]["status"] == "never_rented"
    assert rows["NEVER-1"]["recency_days"] is None
    assert rows["NEVER-1"]["overdue_ratio"] is None

    assert [row["customer_code"] for row in report["at_risk"]] == [
        "BLOCKED-1",
        "RISK-1",
        "EDGE-RISK",
    ]
    assert [row["customer_code"] for row in report["churned"]] == ["CHURN-1", "EDGE-CHURN"]

    assert report["totals"] == {
        "customer_count": 10,
        "customers_with_history": 8,
        "active_count": 4,
        "at_risk_count": 3,
        "churned_count": 2,
        "never_rented_count": 1,
        "churn_rate_percent": 25.0,
        "at_risk_rate_percent": 37.5,
        "completed_rentals": 13,
        "rentals_out": 1,
        "spend_cents": 337000,
        "active_spend_cents": 52000,
        "at_risk_spend_cents": 80000,
        "churned_spend_cents": 205000,
        "never_rented_spend_cents": 0,
    }


def test_past_instant_reproduces_that_days_bands(store: Store) -> None:
    _seed(store)
    rows = _by_code(churn_report(store, as_of="2026-04-01T09:00:00Z"))
    # Nothing had completed yet for ACTIVE-1; EDGE-RISK was still out.
    assert rows["ACTIVE-1"]["status"] == "never_rented"
    assert rows["ACTIVE-1"]["spend_cents"] == 0
    assert rows["EDGE-RISK"]["status"] == "active"
    assert rows["EDGE-RISK"]["rentals_out"] == 1
    assert rows["RISK-1"]["status"] == "active"
    assert rows["RISK-1"]["recency_days"] == 17
    assert rows["EDGE-CHURN"]["status"] == "active"
    assert rows["EDGE-CHURN"]["recency_days"] == 89
    assert rows["CHURN-1"]["status"] == "at_risk"
    assert rows["CHURN-1"]["recency_days"] == 121


def test_custom_thresholds_move_the_bands(store: Store) -> None:
    _seed(store)
    report = churn_report(store, as_of=AS_OF, at_risk_days=30, churned_days=60)
    totals = report["totals"]
    assert totals["active_count"] == 3
    assert totals["at_risk_count"] == 0
    assert totals["churned_count"] == 6
    assert totals["churn_rate_percent"] == 75.0
    assert totals["at_risk_rate_percent"] == 0.0


def test_median_gap_with_even_count_and_single_rental(store: Store) -> None:
    steady = insert_customer(store, "STEADY-1")
    _rental(store, steady, "2025-12-31T09:00:00Z", "2026-01-01T09:00:00Z", 1000)
    _rental(store, steady, "2026-01-10T09:00:00Z", "2026-01-11T09:00:00Z", 1000)
    _rental(store, steady, "2026-01-30T09:00:00Z", "2026-01-31T09:00:00Z", 1000)
    rows = _by_code(churn_report(store, as_of="2026-03-02T09:00:00Z"))
    # Gaps of 10 and 20 days median to 15; 30 days absent is ratio 2.
    assert rows["STEADY-1"]["median_gap_days"] == 15.0
    assert rows["STEADY-1"]["recency_days"] == 30
    assert rows["STEADY-1"]["overdue_ratio"] == 2.0
    assert rows["STEADY-1"]["status"] == "active"
    assert rows["STEADY-1"]["reasons"] == ["recent_return"]


def test_single_customer_and_rows(store: Store) -> None:
    _seed(store)
    row = customer_churn(store, "RISK-1", as_of=AS_OF)
    assert row["as_of"] == AS_OF
    assert row["status"] == "at_risk"
    assert row["contact"] == "risk@example.com"
    assert row["last_returned_at"] == "2026-03-15T09:00:00Z"

    rows = churn_rows(churn_report(store, as_of=AS_OF))
    assert len(rows) == 10
    risk = next(row for row in rows if row["customer_code"] == "RISK-1")
    assert risk == {
        "customer_code": "RISK-1",
        "name": "Fading Hire",
        "blocked": False,
        "status": "at_risk",
        "completed_rentals": 3,
        "rentals_out": 0,
        "upcoming_bookings": 0,
        "last_returned_at": "2026-03-15T09:00:00Z",
        "recency_days": 108,
        "median_gap_days": 30.0,
        "overdue_ratio": 3.6,
        "spend_cents": 30000,
    }
    with raises_code(ValidationError, "bad_report"):
        churn_rows({"customers": "nope"})
    with raises_code(NotFoundError, "customer_not_found"):
        customer_churn(store, "GHOST-1", as_of=AS_OF)


def test_offset_text_matches_utc_and_report_is_read_only(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    utc = churn_report(store, as_of=AS_OF)
    offset = churn_report(store, as_of="2026-07-01T11:00:00+02:00")
    assert offset["totals"] == utc["totals"]
    assert offset["as_of"] == AS_OF
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_empty_store_has_no_invented_rates(store: Store) -> None:
    report = churn_report(store, as_of=AS_OF)
    assert report["customers"] == []
    assert report["at_risk"] == []
    assert report["churned"] == []
    assert report["totals"]["customer_count"] == 0
    assert report["totals"]["churn_rate_percent"] is None
    assert report["totals"]["at_risk_rate_percent"] is None


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"at_risk_days": 0}, "bad_int"),
        ({"at_risk_days": True}, "bad_int"),
        ({"churned_days": 3651}, "bad_int"),
        ({"at_risk_days": 90, "churned_days": 90}, "bad_threshold"),
        ({"at_risk_days": 180, "churned_days": 90}, "bad_threshold"),
        ({"as_of": "2026-07-01T09:00:00.500Z"}, "bad_time"),
        ({"as_of": "2026-07-01T09:00:00"}, "bad_time"),
        ({"as_of": datetime(2026, 7, 1, 9, 0)}, "bad_time"),
    ],
)
def test_validation_refusals(store: Store, kwargs: dict[str, object], code: str) -> None:
    with raises_code(ValidationError, code):
        churn_report(store, **kwargs)  # type: ignore[arg-type]


def test_aware_datetime_as_of_is_accepted(store: Store) -> None:
    _seed(store)
    moment = datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc)
    assert churn_report(store, as_of=moment)["totals"]["churned_count"] == 2
