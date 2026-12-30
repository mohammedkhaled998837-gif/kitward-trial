"""Customer service quality: exact scores over returned rentals."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import insert_customer, insert_reservation, raises_code, seed_fleet
from kitward import customer_service_quality, customer_surveys
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
STARTS = "2026-02-01T00:00:00Z"
ENDS = "2026-03-01T00:00:00Z"


def make_rental(
    store: Store,
    customer_id: int,
    *,
    quoted_cents: int,
    returned_at: str,
) -> int:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(1, 10_000)],
        starts_at="2026-02-02T09:00:00Z",
        ends_at="2026-02-04T09:00:00Z",
        quoted_cents=quoted_cents,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2026-02-02T09:00:00Z', "
        "'2026-02-04T09:00:00Z', ?, 'returned', '2026-02-02T09:00:00Z')",
        (reservation_id, returned_at),
    )
    return int(cursor.lastrowid or 0)


def add_charge(store: Store, rental_id: int, kind: str, amount_cents: int) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) "
        "VALUES (?, ?, ?, '2026-02-04T10:00:00Z')",
        (rental_id, kind, amount_cents),
    )


def add_delivery(store: Store, rental_id: int, status: str, completed_at: str | None) -> None:
    store.connection.execute(
        "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, "
        "created_at, completed_at) VALUES (?, 'delivery', '1 Site Road', "
        "'2026-02-02T09:00:00Z', ?, '2026-02-01T09:00:00Z', ?)",
        (rental_id, status, completed_at),
    )


@pytest.fixture()
def world(store: Store) -> dict[str, Any]:
    """CUST-1 served well, CUST-2 served badly, two never served.

    CUST-1: two hires quoted 20,000 each, surveys 5 and 4, rental
    charges exactly quoted, one on-time delivery, no claims:
    35 + 20 + 15 + 15 + 10 = 95. A third hire returned exactly at
    the window end is outside the half-open cohort.
    CUST-2: one hire quoted 10,000, survey 1, rental charges 12,000,
    damage 5,000, a failed delivery and an open claim:
    0 + 10 + 12 + 0 + 0 = 22.
    """
    seed_fleet(store)
    insert_customer(store, "NEVER")
    with store.transaction():
        first = make_rental(store, 1, quoted_cents=20_000, returned_at="2026-02-04T09:00:00Z")
        second = make_rental(store, 1, quoted_cents=20_000, returned_at="2026-02-10T09:00:00Z")
        make_rental(store, 1, quoted_cents=99_000, returned_at=ENDS)
        bad = make_rental(store, 2, quoted_cents=10_000, returned_at="2026-02-06T09:00:00Z")
        add_charge(store, first, "rental", 20_000)
        add_charge(store, second, "rental", 20_000)
        add_charge(store, bad, "rental", 12_000)
        add_charge(store, bad, "damage", 5_000)
        add_delivery(store, first, "done", "2026-02-02T10:00:00Z")
        add_delivery(store, bad, "failed", None)
        store.connection.execute(
            "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
            "created_at) VALUES (?, 1, 'open', 5000, '2026-02-06T10:00:00Z')",
            (bad,),
        )
    customer_surveys.record_survey(
        store, "tester", first, 5, at=datetime(2026, 2, 5, 9, tzinfo=UTC)
    )
    customer_surveys.record_survey(
        store, "tester", second, 4, at=datetime(2026, 2, 11, 9, tzinfo=UTC)
    )
    customer_surveys.record_survey(store, "tester", bad, 1, at=datetime(2026, 2, 7, 9, tzinfo=UTC))
    return {"first": first, "second": second, "bad": bad}


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def test_report_exact_scores_and_totals(store: Store, world: dict[str, Any]) -> None:
    before = audit_count(store)
    report = customer_service_quality.service_quality_report(store, STARTS, ENDS)
    assert audit_count(store) == before  # read-only
    by_code = {entry["customer_code"]: entry for entry in report["customers"]}
    assert [entry["customer_code"] for entry in report["customers"]] == [
        "CUST-2",
        "CUST-1",
        "CUST-BAD",
        "NEVER",
    ]
    good = by_code["CUST-1"]
    assert good["rank"] == 2
    assert good["score"] == 95.0
    assert good["band"] == "excellent"
    assert good["components"] == {
        "satisfaction": 35.0,
        "condition_friction": 20.0,
        "billing_fairness": 15.0,
        "delivery_reliability": 15.0,
        "dispute_free": 10.0,
    }
    assert good["completed_rentals"] == 2
    assert good["survey_coverage_percent"] == 100.0
    assert good["average_survey_score"] == 4.5
    assert good["reasons"] == []

    bad = by_code["CUST-2"]
    assert bad["rank"] == 1
    assert bad["score"] == 22.0
    assert bad["band"] == "critical"
    assert bad["components"] == {
        "satisfaction": 0.0,
        "condition_friction": 10.0,
        "billing_fairness": 12.0,
        "delivery_reliability": 0.0,
        "dispute_free": 0.0,
    }
    assert bad["low_satisfaction_surveys"] == 1
    assert bad["reasons"] == [
        "low_satisfaction",
        "high_friction",
        "overcharged_vs_quote",
        "delivery_failures",
        "open_claims",
    ]
    for code in ("CUST-BAD", "NEVER"):
        assert by_code[code]["score"] is None
        assert by_code[code]["band"] == "unrated"
        assert by_code[code]["rank"] is None
    assert "blocked_customer" in by_code["CUST-BAD"]["reasons"]

    assert report["band_counts"] == {
        "excellent": 1,
        "good": 0,
        "fair": 0,
        "poor": 0,
        "critical": 1,
        "unrated": 2,
    }
    assert report["totals"] == {
        "customers": 4,
        "rated_customers": 2,
        "unrated_customers": 2,
        "completed_rentals": 3,
        "surveys": 3,
        "survey_coverage_percent": 100.0,
        "low_satisfaction_surveys": 1,
        "average_score": 58.5,
        "worst_customer": "CUST-2",
        "quoted_cents": 50_000,
        "friction_cents": 5_000,
        "deliveries_terminal": 2,
        "deliveries_failed": 1,
        "claims": 1,
        "open_claims": 1,
        "watchlist_count": 1,
    }
    assert [item["customer_code"] for item in report["watchlist"]] == ["CUST-2"]


def test_limit_caps_list_only(store: Store, world: dict[str, Any]) -> None:
    report = customer_service_quality.service_quality_report(store, STARTS, ENDS, limit=1)
    assert [entry["customer_code"] for entry in report["customers"]] == ["CUST-2"]
    assert report["listed_customers"] == 1
    assert report["totals"]["customers"] == 4
    assert report["totals"]["average_score"] == 58.5


def test_no_survey_renormalises(store: Store) -> None:
    seed_fleet(store)
    with store.transaction():
        rental = make_rental(store, 1, quoted_cents=10_000, returned_at="2026-02-04T09:00:00Z")
        add_charge(store, rental, "rental", 9_000)  # under quote: no penalty
    entry = customer_service_quality.customer_service_quality(store, "CUST-1", STARTS, ENDS)
    assert entry["components"]["satisfaction"] is None
    assert entry["components"]["delivery_reliability"] is None
    assert entry["score"] == 100.0  # 20 + 15 + 10 over 45 applicable
    assert entry["reasons"] == ["no_surveys"]
    assert entry["survey_coverage_percent"] == 0.0
    assert entry["average_survey_score"] is None


def test_single_rows_and_unknown(store: Store, world: dict[str, Any]) -> None:
    single = customer_service_quality.customer_service_quality(store, "CUST-2", STARTS, ENDS)
    assert single["rank"] == 1
    assert single["score"] == 22.0
    with raises_code(NotFoundError, "customer_not_found"):
        customer_service_quality.customer_service_quality(store, "NOPE", STARTS, ENDS)
    report = customer_service_quality.service_quality_report(store, STARTS, ENDS)
    rows = customer_service_quality.service_quality_rows(report)
    assert rows[0]["customer_code"] == "CUST-2"
    assert rows[0]["satisfaction"] == 0.0
    assert rows[0]["reasons"] == (
        "low_satisfaction,high_friction,overcharged_vs_quote,delivery_failures,open_claims"
    )
    with raises_code(ValidationError, "bad_report"):
        customer_service_quality.service_quality_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_service_quality.service_quality_rows({})


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = customer_service_quality.service_quality_report(store, STARTS, ENDS)
    assert report["customers"] == []
    assert report["totals"]["average_score"] is None
    assert report["totals"]["worst_customer"] is None
    assert report["totals"]["survey_coverage_percent"] is None
    offset = customer_service_quality.service_quality_report(
        store, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert offset["starts_at"] == STARTS
    assert offset["ends_at"] == ENDS


def test_validation_matrix(store: Store) -> None:
    seed_fleet(store)
    report = customer_service_quality.service_quality_report
    with raises_code(ValidationError, "bad_window"):
        report(store, ENDS, STARTS)
    with raises_code(ValidationError, "bad_window"):
        report(store, STARTS, STARTS)
    with raises_code(ValidationError, "bad_time"):
        report(store, "2026-02-01T00:00:00.500Z", ENDS)
    with raises_code(ValidationError, "bad_time"):
        report(store, datetime(2026, 2, 1), ENDS)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        report(store, datetime(2026, 2, 1, tzinfo=OffsetLess()), ENDS)
    with raises_code(ValidationError, "bad_int"):
        report(store, STARTS, ENDS, limit=0)
    with raises_code(ValidationError, "bad_int"):
        report(store, STARTS, ENDS, limit=True)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        report(store, STARTS, ENDS, limit=10**5000)
