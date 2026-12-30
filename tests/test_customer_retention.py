"""Retention cohorts by first completed hire, exact at the boundaries."""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import (
    assert_offset_report_read_only,
    assert_validation_refusals,
    insert_customer,
    raises_code,
)
from conftest import customer_rental_row as _rental
from kitward.customer_retention import cohort_retention, retention_report, retention_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _seed(store: Store) -> None:
    # January cohort: A1 hires Jan/Feb/Mar, A2 skips February, A3 once.
    a1 = insert_customer(store, "A1")
    first = _rental(store, a1, "2026-01-10T09:00:00Z", "2026-01-12T09:00:00Z", 10000)
    _rental(store, a1, "2026-02-10T09:00:00Z", "2026-02-12T09:00:00Z", 20000)
    _rental(store, a1, "2026-03-10T09:00:00Z", "2026-03-12T09:00:00Z", 30000)
    # Recorded after the evaluation instant: invisible to spend.
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'other', 999999, '', '2026-07-02T09:00:00Z')",
        (first,),
    )

    a2 = insert_customer(store, "A2")
    _rental(store, a2, "2026-01-15T09:00:00Z", "2026-01-17T09:00:00Z", 10000)
    march = _rental(store, a2, "2026-03-15T09:00:00Z", "2026-03-17T09:00:00Z", 10000)
    # A damage credit recorded in March nets against the March cell.
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'damage', -2000, '', '2026-03-20T09:00:00Z')",
        (march,),
    )

    a3 = insert_customer(store, "A3")
    _rental(store, a3, "2026-01-20T09:00:00Z", "2026-01-22T09:00:00Z", 5000)
    # Still out in June: not completed, so June retains nobody.
    _rental(store, a3, "2026-06-01T09:00:00Z", None, 9000)

    # February cohort: B1 returns in April and again in partial July,
    # B2 never comes back (the March hire returns after as_of).
    b1 = insert_customer(store, "B1")
    _rental(store, b1, "2026-02-05T09:00:00Z", "2026-02-07T09:00:00Z", 40000)
    _rental(store, b1, "2026-04-05T09:00:00Z", "2026-04-07T09:00:00Z", 40000)
    _rental(store, b1, "2026-07-01T07:00:00Z", "2026-07-01T08:00:00Z", 7000)

    b2 = insert_customer(store, "B2")
    _rental(store, b2, "2026-02-20T09:00:00Z", "2026-02-22T09:00:00Z", 10000)
    _rental(store, b2, "2026-03-20T09:00:00Z", "2026-07-05T09:00:00Z", 11000)

    # June cohort: two hires in the acquisition month, one active month.
    c1 = insert_customer(store, "C1")
    _rental(store, c1, "2026-06-10T09:00:00Z", "2026-06-12T09:00:00Z", 60000)
    _rental(store, c1, "2026-06-20T09:00:00Z", "2026-06-22T09:00:00Z", 0)

    insert_customer(store, "NEVER-1")

    future = insert_customer(store, "FUTURE-REG")
    store.connection.execute(
        "UPDATE customers SET created_at = '2026-08-01T09:00:00Z' WHERE id = ?", (future,)
    )


def _cohorts(report: dict[str, object]) -> dict[str, dict[str, object]]:
    cohorts = report["cohorts"]
    assert isinstance(cohorts, list)
    return {str(row["cohort"]): row for row in cohorts}


def _cells(row: dict[str, object]) -> list[dict[str, object]]:
    cells = row["cells"]
    assert isinstance(cells, list)
    return cells


def test_cohort_curves_are_exact(store: Store) -> None:
    _seed(store)
    report = retention_report(store, as_of=AS_OF)
    assert report["as_of"] == AS_OF
    cohorts = _cohorts(report)
    assert list(cohorts) == ["2026-01", "2026-02", "2026-06"]

    january = cohorts["2026-01"]
    assert january["cohort_size"] == 3
    assert january["customer_codes"] == ["A1", "A2", "A3"]
    assert january["repeat_customers"] == 2
    assert january["repeat_rate_percent"] == 66.67
    assert january["rentals"] == 6
    assert january["spend_cents"] == 83000
    assert [
        (
            cell["period"],
            cell["complete"],
            cell["retained_customers"],
            cell["retention_percent"],
            cell["rentals"],
            cell["spend_cents"],
        )
        for cell in _cells(january)
    ] == [
        ("2026-01", True, 3, 100.0, 3, 25000),
        ("2026-02", True, 1, 33.33, 1, 20000),
        ("2026-03", True, 2, 66.67, 2, 38000),
        ("2026-04", True, 0, 0.0, 0, 0),
        ("2026-05", True, 0, 0.0, 0, 0),
        ("2026-06", True, 0, 0.0, 0, 0),
        ("2026-07", False, 0, 0.0, 0, 0),
    ]

    february = cohorts["2026-02"]
    assert february["cohort_size"] == 2
    assert february["repeat_customers"] == 1
    assert february["repeat_rate_percent"] == 50.0
    assert february["rentals"] == 4
    assert february["spend_cents"] == 97000
    assert [
        (cell["period"], cell["complete"], cell["retained_customers"], cell["spend_cents"])
        for cell in _cells(february)
    ] == [
        ("2026-02", True, 2, 50000),
        ("2026-03", True, 0, 0),
        ("2026-04", True, 1, 40000),
        ("2026-05", True, 0, 0),
        ("2026-06", True, 0, 0),
        ("2026-07", False, 1, 7000),
    ]
    assert _cells(february)[5]["retention_percent"] == 50.0

    june = cohorts["2026-06"]
    assert june["cohort_size"] == 1
    assert june["repeat_customers"] == 0
    assert june["repeat_rate_percent"] == 0.0
    assert june["rentals"] == 2
    assert june["spend_cents"] == 60000
    assert [
        (cell["period"], cell["complete"], cell["retained_customers"], cell["rentals"])
        for cell in _cells(june)
    ] == [("2026-06", True, 1, 2), ("2026-07", False, 0, 0)]


def test_by_offset_and_totals_reconcile(store: Store) -> None:
    _seed(store)
    report = retention_report(store, as_of=AS_OF)
    # Complete cells only: partial July never enters the curve, so
    # offset 6 (January's July) is absent entirely.
    assert report["by_offset"] == [
        {
            "offset": 0,
            "cohort_count": 3,
            "cohort_customers": 6,
            "retained_customers": 6,
            "retention_percent": 100.0,
            "rentals": 7,
            "spend_cents": 135000,
        },
        {
            "offset": 1,
            "cohort_count": 2,
            "cohort_customers": 5,
            "retained_customers": 1,
            "retention_percent": 20.0,
            "rentals": 1,
            "spend_cents": 20000,
        },
        {
            "offset": 2,
            "cohort_count": 2,
            "cohort_customers": 5,
            "retained_customers": 3,
            "retention_percent": 60.0,
            "rentals": 3,
            "spend_cents": 78000,
        },
        {
            "offset": 3,
            "cohort_count": 2,
            "cohort_customers": 5,
            "retained_customers": 0,
            "retention_percent": 0.0,
            "rentals": 0,
            "spend_cents": 0,
        },
        {
            "offset": 4,
            "cohort_count": 2,
            "cohort_customers": 5,
            "retained_customers": 0,
            "retention_percent": 0.0,
            "rentals": 0,
            "spend_cents": 0,
        },
        {
            "offset": 5,
            "cohort_count": 1,
            "cohort_customers": 3,
            "retained_customers": 0,
            "retention_percent": 0.0,
            "rentals": 0,
            "spend_cents": 0,
        },
    ]
    assert report["totals"] == {
        "customer_count": 7,
        "cohort_customer_count": 6,
        "never_rented_count": 1,
        "excluded_not_yet_registered_count": 1,
        "cohort_count": 3,
        "completed_rentals": 12,
        "spend_cents": 240000,
        "repeat_customers": 3,
        "repeat_rate_percent": 50.0,
        "average_active_months": 1.83,
        "spend_per_cohort_customer_cents": 40000.0,
    }


def test_past_instant_reproduces_that_day(store: Store) -> None:
    _seed(store)
    report = retention_report(store, as_of="2026-03-01T09:00:00Z")
    cohorts = _cohorts(report)
    assert list(cohorts) == ["2026-01", "2026-02"]
    # March hires and the March credit are still in the future.
    assert cohorts["2026-01"]["spend_cents"] == 45000
    assert cohorts["2026-01"]["rentals"] == 4
    assert [
        (cell["period"], cell["complete"], cell["retained_customers"])
        for cell in _cells(cohorts["2026-01"])
    ] == [("2026-01", True, 3), ("2026-02", True, 1), ("2026-03", False, 0)]
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["cohort_customer_count"] == 5
    # C1 has not hired yet and NEVER-1 never does.
    assert totals["never_rented_count"] == 2
    assert totals["completed_rentals"] == 6
    assert totals["spend_cents"] == 95000


def test_limit_keeps_most_recent_cohorts_totals_intact(store: Store) -> None:
    _seed(store)
    report = retention_report(store, as_of=AS_OF, limit=2)
    assert list(_cohorts(report)) == ["2026-02", "2026-06"]
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["cohort_count"] == 3
    assert totals["spend_cents"] == 240000
    by_offset = report["by_offset"]
    assert isinstance(by_offset, list)
    assert by_offset[0]["cohort_customers"] == 6


def test_single_cohort_and_rows(store: Store) -> None:
    _seed(store)
    january = cohort_retention(store, "2026-01", as_of=AS_OF)
    assert january["as_of"] == AS_OF
    assert january["cohort"] == "2026-01"
    assert january["cohort_size"] == 3
    assert january["spend_cents"] == 83000

    rows = retention_rows(retention_report(store, as_of=AS_OF))
    assert len(rows) == 7 + 6 + 2
    assert rows[0] == {
        "cohort": "2026-01",
        "cohort_size": 3,
        "offset": 0,
        "period": "2026-01",
        "complete": True,
        "retained_customers": 3,
        "retention_percent": 100.0,
        "rentals": 3,
        "spend_cents": 25000,
    }
    assert rows[-1]["cohort"] == "2026-06"
    assert rows[-1]["period"] == "2026-07"
    assert rows[-1]["complete"] is False

    with raises_code(NotFoundError, "cohort_not_found"):
        cohort_retention(store, "2025-12", as_of=AS_OF)
    for bad in ("2026-13", "2026-1", "Jan 2026", ""):
        with raises_code(ValidationError, "bad_cohort"):
            cohort_retention(store, bad, as_of=AS_OF)
    assert_validation_refusals(
        ("bad_report", lambda: retention_rows({"cohorts": "nope"})),
        ("bad_report", lambda: retention_rows({})),
    )


def test_offset_text_and_read_only(store: Store) -> None:
    _seed(store)
    assert_offset_report_read_only(store, retention_report, AS_OF)


def test_empty_store(store: Store) -> None:
    report = retention_report(store, as_of=AS_OF)
    assert report["cohorts"] == []
    assert report["by_offset"] == []
    assert report["totals"] == {
        "customer_count": 0,
        "cohort_customer_count": 0,
        "never_rented_count": 0,
        "excluded_not_yet_registered_count": 0,
        "cohort_count": 0,
        "completed_rentals": 0,
        "spend_cents": 0,
        "repeat_customers": 0,
        "repeat_rate_percent": None,
        "average_active_months": None,
        "spend_per_cohort_customer_cents": None,
    }
    assert retention_rows(report) == []


@pytest.mark.parametrize("kwargs", [{"limit": 0}, {"limit": -1}, {"limit": 1001}, {"limit": True}])
def test_limit_validation(store: Store, kwargs: dict[str, object]) -> None:
    with raises_code(ValidationError, "bad_int"):
        retention_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]


def test_absurd_limit_and_bad_instants(store: Store) -> None:
    # Refused typed, without rendering the absurd value.
    assert_validation_refusals(
        ("bad_int", lambda: retention_report(store, as_of=AS_OF, limit=10**5000)),
        ("bad_time", lambda: retention_report(store, as_of="2026-07-01T09:00:00.500Z")),
        ("bad_time", lambda: retention_report(store, as_of="2026-07-01T09:00:00")),
        ("bad_time", lambda: retention_report(store, as_of=datetime(2026, 7, 1, 9, 0))),
    )
