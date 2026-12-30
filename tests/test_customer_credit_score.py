"""Credit scores from payment behaviour, exact at every component."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.customer_credit_score import (
    credit_score_report,
    credit_score_rows,
    customer_credit_score,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _rental(
    store: Store,
    customer_id: int,
    checked_out_at: str,
    due_at: str,
    charge_cents: int,
    *,
    deposit_held_cents: int = 0,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', ?, ?, ?)",
        (
            customer_id,
            checked_out_at,
            due_at,
            charge_cents,
            deposit_held_cents,
            checked_out_at,
        ),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', ?, ?)",
        (
            reservation_id,
            checked_out_at,
            due_at,
            due_at,
            deposit_held_cents,
            checked_out_at,
        ),
    )
    rental_id = int(cursor.lastrowid or 0)
    if charge_cents:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, 'rental', ?, '', ?)",
            (rental_id, charge_cents, checked_out_at),
        )
    return rental_id


def _pay(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    at: str,
    note: str = "",
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, note, "
        "created_at) VALUES (?, ?, ?, ?, 'card', ?, ?)",
        (customer_id, rental_id, kind, amount_cents, note, at),
    )


def _seed(store: Store) -> None:
    prompt = insert_customer(store, "PROMPT-1", credit_limit_cents=100000)
    for month in range(1, 7):
        rental = _rental(
            store,
            prompt,
            f"2026-{month:02d}-01T09:00:00Z",
            f"2026-{month:02d}-03T09:00:00Z",
            10000,
        )
        _pay(store, prompt, rental, "payment", 10000, f"2026-{month:02d}-10T09:00:00Z")
    # Recorded after the evaluation instant: invisible to the score.
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'other', 999999, '', '2026-07-02T09:00:00Z')",
        (rental,),
    )
    _pay(store, prompt, rental, "payment", 999999, "2026-07-02T09:00:00Z")

    late = insert_customer(store, "LATE-1")
    rental = _rental(store, late, "2026-04-29T09:00:00Z", "2026-05-01T09:00:00Z", 10000)
    # Deadline is 15 May with default terms; paid 30 whole days late.
    _pay(store, late, rental, "payment", 10000, "2026-06-14T09:00:00Z")

    overdue = insert_customer(store, "OVERDUE-1")
    _rental(store, overdue, "2026-03-30T09:00:00Z", "2026-04-01T09:00:00Z", 20000)

    written_off = insert_customer(store, "WRITEOFF-1")
    rental = _rental(store, written_off, "2026-04-29T09:00:00Z", "2026-05-01T09:00:00Z", 10000)
    _pay(store, written_off, rental, "writeoff", 10000, "2026-05-10T09:00:00Z")

    partial = insert_customer(store, "PARTIAL-1", credit_limit_cents=10000)
    rental = _rental(store, partial, "2026-05-30T09:00:00Z", "2026-06-01T09:00:00Z", 20000)
    _pay(store, partial, rental, "payment", 5000, "2026-06-10T09:00:00Z")

    insert_customer(store, "NEW-1")

    current = insert_customer(store, "CURRENT-1")
    _rental(store, current, "2026-06-23T09:00:00Z", "2026-06-25T09:00:00Z", 10000)

    refunded = insert_customer(store, "REFUND-1")
    rental = _rental(
        store,
        refunded,
        "2026-02-27T09:00:00Z",
        "2026-03-01T09:00:00Z",
        10000,
        deposit_held_cents=50000,
    )
    _pay(store, refunded, rental, "payment", 10000, "2026-03-10T09:00:00Z")
    _pay(store, refunded, rental, "refund", 50000, "2026-03-11T09:00:00Z", "deposit refund")
    # An ordinary refund reopens the settled rental; repayment lands
    # 30 whole days after the 15 March deadline.
    _pay(store, refunded, rental, "refund", 10000, "2026-03-20T09:00:00Z", "goodwill")
    _pay(store, refunded, rental, "payment", 10000, "2026-04-14T09:00:00Z")

    blocked = insert_customer(store, "BLOCKED-1", blocked=1)
    rental = _rental(store, blocked, "2026-05-30T09:00:00Z", "2026-06-01T09:00:00Z", 10000)
    _pay(store, blocked, rental, "payment", 10000, "2026-06-05T09:00:00Z")


def _by_code(report: dict[str, object]) -> dict[str, dict[str, object]]:
    customers = report["customers"]
    assert isinstance(customers, list)
    return {str(row["customer_code"]): row for row in customers}


def test_scores_components_and_bands_exact(store: Store) -> None:
    _seed(store)
    report = credit_score_report(store, as_of=AS_OF)
    rows = _by_code(report)
    assert report["as_of"] == AS_OF
    assert report["payment_terms_days"] == 14
    assert [row["customer_code"] for row in report["customers"]] == sorted(rows)

    prompt = rows["PROMPT-1"]
    assert prompt["score"] == 100.0
    assert prompt["band"] == "excellent"
    assert prompt["confidence"] == "high"
    assert prompt["reasons"] == ["clean_record"]
    assert prompt["components"] == {
        "timeliness": 40.0,
        "completeness": 25.0,
        "utilisation": 20.0,
        "writeoff_conduct": 15.0,
    }
    assert prompt["obligations"] == 6
    assert prompt["on_time_rate_percent"] == 100.0
    assert prompt["average_late_days"] == 0.0
    assert prompt["balance_cents"] == 0
    assert prompt["utilisation_percent"] == 0.0
    # 60,000 cents over 181 active days, doubled for excellent.
    assert prompt["average_monthly_obligations_cents"] == 9944
    assert prompt["recommended_limit_cents"] == 19889

    late = rows["LATE-1"]
    assert late["score"] == 80.0
    assert late["band"] == "good"
    assert late["confidence"] == "low"
    assert late["components"]["timeliness"] == 20.0
    assert late["average_late_days"] == 30.0
    assert late["max_late_days"] == 30
    assert late["on_time_rate_percent"] == 0.0
    assert late["reasons"] == ["severe_lateness", "thin_history"]

    overdue = rows["OVERDUE-1"]
    assert overdue["score"] == 15.0
    assert overdue["band"] == "critical"
    assert overdue["components"] == {
        "timeliness": 0.0,
        "completeness": 0.0,
        "utilisation": 0.0,
        "writeoff_conduct": 15.0,
    }
    assert overdue["overdue_cents"] == 20000
    assert overdue["oldest_overdue_days"] == 77
    assert overdue["average_late_days"] == 77.0
    assert overdue["recommended_limit_cents"] == 0
    assert overdue["reasons"] == [
        "severe_lateness",
        "currently_overdue",
        "thin_history",
    ]

    written_off = rows["WRITEOFF-1"]
    assert written_off["score"] == 85.0
    assert written_off["band"] == "excellent"
    assert written_off["components"]["writeoff_conduct"] == 0.0
    assert written_off["writeoff_cents"] == 10000
    assert written_off["balance_cents"] == 0
    assert written_off["reasons"] == ["writeoffs", "thin_history"]

    partial = rows["PARTIAL-1"]
    assert partial["score"] == 50.58
    assert partial["band"] == "poor"
    assert partial["components"] == {
        "timeliness": 29.33,
        "completeness": 6.25,
        "utilisation": 0.0,
        "writeoff_conduct": 15.0,
    }
    assert partial["balance_cents"] == 15000
    assert partial["overdue_cents"] == 15000
    assert partial["oldest_overdue_days"] == 16
    assert partial["utilisation_percent"] == 150.0
    assert partial["reasons"] == [
        "late_payments",
        "currently_overdue",
        "over_credit_limit",
        "thin_history",
    ]

    new = rows["NEW-1"]
    assert new["score"] is None
    assert new["band"] == "unrated"
    assert new["reasons"] == ["no_payment_history"]
    assert new["on_time_rate_percent"] is None
    assert new["recommended_limit_cents"] == 0

    current = rows["CURRENT-1"]
    assert current["score"] == 100.0
    assert current["band"] == "excellent"
    assert current["confidence"] == "low"
    assert current["due_obligations"] == 0
    assert current["balance_cents"] == 10000
    assert current["overdue_cents"] == 0
    assert current["reasons"] == ["thin_history"]

    refunded = rows["REFUND-1"]
    assert refunded["score"] == 80.0
    assert refunded["average_late_days"] == 30.0
    assert refunded["balance_cents"] == 0
    assert refunded["deposit_held_cents"] == 0
    assert refunded["settlements_cents"] == 10000

    blocked = rows["BLOCKED-1"]
    assert blocked["score"] == 100.0
    assert blocked["blocked"] is True
    assert blocked["reasons"] == ["thin_history", "blocked"]

    assert report["totals"] == {
        "customer_count": 9,
        "rated_count": 8,
        "unrated_count": 1,
        "excellent_count": 4,
        "good_count": 2,
        "fair_count": 0,
        "poor_count": 1,
        "critical_count": 1,
        "average_score": 76.32,
        "obligations_cents": 150000,
        "balance_cents": 45000,
        "overdue_cents": 35000,
        "overdue_customer_count": 2,
        "writeoff_cents": 10000,
        "blocked_count": 1,
    }
    assert [row["customer_code"] for row in report["watchlist"]] == [
        "OVERDUE-1",
        "PARTIAL-1",
    ]


def test_untied_settlement_clears_oldest_deadline_first(store: Store) -> None:
    customer = insert_customer(store, "UNTIED-1")
    older = _rental(store, customer, "2026-04-29T09:00:00Z", "2026-05-01T09:00:00Z", 10000)
    _rental(store, customer, "2026-05-30T09:00:00Z", "2026-06-01T09:00:00Z", 10000)
    # One untied payment on the older deadline settles that obligation
    # on time; the newer one is 16 days overdue at the evaluation.
    _pay(store, customer, None, "payment", 10000, "2026-05-15T09:00:00Z")
    row = customer_credit_score(store, "UNTIED-1", as_of=AS_OF)
    assert row["settled_obligations"] == 1
    assert row["on_time_obligations"] == 1
    assert row["overdue_cents"] == 10000
    assert row["oldest_overdue_days"] == 16
    # Timeliness: (40 * 10000 + 40 * 44/60 * 10000) / 20000.
    assert row["components"]["timeliness"] == 34.67
    assert row["components"]["completeness"] == 12.5
    # Utilisation: overdue is half of lifetime obligations.
    assert row["components"]["utilisation"] == 10.0
    assert row["score"] == 72.17
    assert row["band"] == "good"
    assert older > 0


def test_terms_and_past_instant_reproduce_scores(store: Store) -> None:
    _seed(store)
    # Zero terms move the deadline to the due instant: LATE-1 is then
    # 44 days late, timeliness 40 * 16/60.
    row = customer_credit_score(store, "LATE-1", as_of=AS_OF, payment_terms_days=0)
    assert row["components"]["timeliness"] == 10.67
    assert row["score"] == 70.67
    assert row["max_late_days"] == 44
    # At 1 June the late payment had not happened: 17 days overdue.
    past = customer_credit_score(store, "LATE-1", as_of="2026-06-01T09:00:00Z")
    assert past["settled_obligations"] == 0
    assert past["overdue_cents"] == 10000
    assert past["oldest_overdue_days"] == 17
    # Offset text names the same instant as the Z form.
    offset = customer_credit_score(store, "LATE-1", as_of="2026-07-01T11:00:00+02:00")
    assert offset["as_of"] == AS_OF
    assert offset["score"] == 80.0


def test_rows_single_and_read_only(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = credit_score_report(store, as_of=AS_OF)
    assert audit_count(store) == before
    rows = credit_score_rows(report)
    assert len(rows) == 9
    prompt = next(row for row in rows if row["customer_code"] == "PROMPT-1")
    assert prompt == {
        "customer_code": "PROMPT-1",
        "name": "Customer PROMPT-1",
        "blocked": False,
        "score": 100.0,
        "band": "excellent",
        "confidence": "high",
        "obligations": 6,
        "on_time_rate_percent": 100.0,
        "average_late_days": 0.0,
        "balance_cents": 0,
        "overdue_cents": 0,
        "oldest_overdue_days": None,
        "credit_limit_cents": 100000,
        "recommended_limit_cents": 19889,
    }
    single = customer_credit_score(store, "PARTIAL-1", as_of=AS_OF)
    assert single["as_of"] == AS_OF
    assert single["payment_terms_days"] == 14
    assert single["score"] == 50.58
    with raises_code(ValidationError, "bad_report"):
        credit_score_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        credit_score_rows({})


def test_empty_store_and_validation(store: Store) -> None:
    report = credit_score_report(store, as_of=AS_OF)
    assert report["customers"] == []
    assert report["watchlist"] == []
    assert report["totals"]["average_score"] is None
    assert report["totals"]["customer_count"] == 0
    with raises_code(NotFoundError, "customer_not_found"):
        customer_credit_score(store, "GHOST-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_code"):
        customer_credit_score(store, "not a code", as_of=AS_OF)
    for terms in (-1, 366, True):
        with raises_code(ValidationError, "bad_int"):
            credit_score_report(store, as_of=AS_OF, payment_terms_days=terms)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        credit_score_report(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        credit_score_report(store, as_of=datetime(2026, 7, 1, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        credit_score_report(
            store,
            as_of=datetime(2026, 7, 1, 9, 0, 0, 1, tzinfo=timezone.utc),
        )
    # Aware datetimes are accepted and normalised to UTC.
    moment = datetime(2026, 7, 1, 11, 0, tzinfo=timezone(timedelta(hours=2)))
    assert credit_score_report(store, as_of=moment)["as_of"] == AS_OF


@pytest.mark.parametrize(
    ("paid_at", "expected_score"),
    [
        ("2026-05-15T09:00:00Z", 100.0),  # exactly on the deadline
        ("2026-05-16T09:00:00Z", 99.33),  # one day late: 40 * 59/60
        ("2026-07-14T09:00:00Z", 60.0),  # sixty days late: no timeliness
    ],
)
def test_deadline_boundaries(store: Store, paid_at: str, expected_score: float) -> None:
    customer = insert_customer(store, "EDGE-1")
    rental = _rental(store, customer, "2026-04-29T09:00:00Z", "2026-05-01T09:00:00Z", 10000)
    _pay(store, customer, rental, "payment", 10000, paid_at)
    row = customer_credit_score(store, "EDGE-1", as_of="2026-08-01T09:00:00Z")
    assert row["score"] == expected_score
