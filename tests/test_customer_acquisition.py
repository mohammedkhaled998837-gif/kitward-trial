"""Customer acquisition: conversion, speed and new-customer revenue."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.customer_acquisition import (
    acquisition_report,
    acquisition_rows,
    customer_acquisition,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _customer(store: Store, code: str, registered_at: str) -> int:
    customer_id = insert_customer(store, code)
    store.connection.execute(
        "UPDATE customers SET created_at = ? WHERE id = ?",
        (registered_at, customer_id),
    )
    return customer_id


def _rental(
    store: Store,
    customer_id: int,
    checked_out_at: str,
    returned_at: str | None,
    charge_cents: int,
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
            (rental_id, charge_cents, checked_out_at),
        )
    return rental_id


def _seed(store: Store) -> None:
    # January registrations: A1 converts in 10 days and repeats,
    # A2 in 60 days, A3 never.
    a1 = _customer(store, "A1", "2026-01-01T09:00:00Z")
    first = _rental(store, a1, "2026-01-11T09:00:00Z", "2026-01-13T09:00:00Z", 10000)
    _rental(store, a1, "2026-02-10T09:00:00Z", "2026-02-12T09:00:00Z", 20000)
    # Recorded after the evaluation instant: invisible to spend.
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'other', 999999, '', '2026-07-02T09:00:00Z')",
        (first,),
    )
    a2 = _customer(store, "A2", "2026-01-15T09:00:00Z")
    _rental(store, a2, "2026-03-16T09:00:00Z", "2026-03-18T09:00:00Z", 30000)
    _customer(store, "A3", "2026-01-20T09:00:00Z")

    # February registrations: B1 converts in half a day and repeats
    # in April (a damage credit nets), B2 takes 120 days.
    b1 = _customer(store, "B1", "2026-02-01T09:00:00Z")
    _rental(store, b1, "2026-02-01T21:00:00Z", "2026-02-03T09:00:00Z", 40000)
    april = _rental(store, b1, "2026-04-05T09:00:00Z", "2026-04-07T09:00:00Z", 10000)
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'damage', -2000, '', '2026-04-06T09:00:00Z')",
        (april,),
    )
    b2 = _customer(store, "B2", "2026-02-10T09:00:00Z")
    _rental(store, b2, "2026-06-10T09:00:00Z", "2026-06-12T09:00:00Z", 5000)

    # F1 converts in exactly 30 days; E1's first hire is still out,
    # so E1 is waiting, not acquired.
    f1 = _customer(store, "F1", "2026-04-15T09:00:00Z")
    _rental(store, f1, "2026-05-15T09:00:00Z", "2026-05-17T09:00:00Z", 7000)
    e1 = _customer(store, "E1", "2026-05-01T09:00:00Z")
    _rental(store, e1, "2026-06-01T09:00:00Z", None, 9000)

    # June registrations: C1 converts in 19 days and repeats within
    # the month, D1 is still waiting.
    c1 = _customer(store, "C1", "2026-06-01T09:00:00Z")
    _rental(store, c1, "2026-06-20T09:00:00Z", "2026-06-22T09:00:00Z", 60000)
    _rental(store, c1, "2026-06-25T09:00:00Z", "2026-06-27T09:00:00Z", 0)
    _customer(store, "D1", "2026-06-25T09:00:00Z")

    # Registered over a year ago and never acquired; one future row.
    _customer(store, "NEVER-1", "2025-06-01T09:00:00Z")
    _customer(store, "FUTURE-REG", "2026-08-01T09:00:00Z")


def _by_period(rows: object) -> dict[str, dict[str, object]]:
    assert isinstance(rows, list)
    return {str(row["period"]): row for row in rows}


def test_totals_are_exact(store: Store) -> None:
    _seed(store)
    report = acquisition_report(store, as_of=AS_OF)
    assert report["as_of"] == AS_OF
    assert report["totals"] == {
        "registered_customers": 10,
        "acquired_customers": 6,
        "waiting_customers": 4,
        "conversion_percent": 60.0,
        "acquired_within_30_days": 4,
        "within_30_days_percent": 40.0,
        "acquired_within_90_days": 5,
        "within_90_days_percent": 50.0,
        "median_days_to_first_hire": 24.5,
        "mean_days_to_first_hire": 39.92,
        "first_hire_revenue_cents": 152000,
        "average_first_hire_cents": 25333.33,
        "excluded_not_yet_registered_count": 1,
        "acquired_before_registration_count": 0,
        "fastest_days_to_first_hire": 0.5,
        "slowest_days_to_first_hire": 120.0,
        "repeat_customers": 3,
        "repeat_rate_percent": 50.0,
        "completed_rentals": 9,
        "revenue_cents": 180000,
        "new_customer_share_percent": 84.44,
        "waiting_by_age": {
            "within_30_days": 1,
            "31_to_90_days": 1,
            "91_to_365_days": 1,
            "over_365_days": 1,
        },
        "latest_complete_period": "2026-06",
        "latest_complete_acquired_customers": 2,
        "previous_complete_period": "2026-05",
        "previous_complete_acquired_customers": 1,
        "growth_percent": 100.0,
    }


def test_registration_cohorts_are_exact(store: Store) -> None:
    _seed(store)
    report = acquisition_report(store, as_of=AS_OF)
    cohorts = _by_period(report["registration_cohorts"])
    # Zero-filled from the oldest registration to the partial month.
    assert list(cohorts) == [
        "2025-06",
        "2025-07",
        "2025-08",
        "2025-09",
        "2025-10",
        "2025-11",
        "2025-12",
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
        "2026-07",
    ]
    january = cohorts["2026-01"]
    assert january["complete"] is True
    assert january["customer_codes"] == ["A1", "A2", "A3"]
    assert january["registered_customers"] == 3
    assert january["acquired_customers"] == 2
    assert january["waiting_customers"] == 1
    assert january["conversion_percent"] == 66.67
    assert january["acquired_within_30_days"] == 1
    assert january["within_30_days_percent"] == 33.33
    assert january["acquired_within_90_days"] == 2
    assert january["within_90_days_percent"] == 66.67
    assert january["median_days_to_first_hire"] == 35.0
    assert january["mean_days_to_first_hire"] == 35.0
    assert january["first_hire_revenue_cents"] == 40000
    assert january["average_first_hire_cents"] == 20000.0

    february = cohorts["2026-02"]
    assert february["conversion_percent"] == 100.0
    assert february["acquired_within_30_days"] == 1
    assert february["acquired_within_90_days"] == 1
    assert february["median_days_to_first_hire"] == 60.25
    assert february["first_hire_revenue_cents"] == 45000
    assert february["average_first_hire_cents"] == 22500.0

    # A silent month is zero-filled with no invented percentages.
    march = cohorts["2026-03"]
    assert march["registered_customers"] == 0
    assert march["conversion_percent"] is None
    assert march["median_days_to_first_hire"] is None
    assert march["average_first_hire_cents"] is None

    # Exactly 30 days counts as within 30 days.
    april = cohorts["2026-04"]
    assert april["acquired_within_30_days"] == 1
    assert april["median_days_to_first_hire"] == 30.0

    # E1's first hire is still out: registered, not acquired.
    may = cohorts["2026-05"]
    assert may["registered_customers"] == 1
    assert may["acquired_customers"] == 0
    assert may["conversion_percent"] == 0.0

    june = cohorts["2026-06"]
    assert june["registered_customers"] == 2
    assert june["acquired_customers"] == 1
    assert june["conversion_percent"] == 50.0
    assert june["median_days_to_first_hire"] == 19.0
    assert june["first_hire_revenue_cents"] == 60000

    assert cohorts["2026-07"]["complete"] is False
    assert cohorts["2025-06"]["waiting_customers"] == 1


def test_acquisition_months_are_exact(store: Store) -> None:
    _seed(store)
    report = acquisition_report(store, as_of=AS_OF)
    months = _by_period(report["acquisition_months"])
    assert list(months) == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
        "2026-07",
    ]
    january = months["2026-01"]
    assert january["acquired_customers"] == 1
    assert january["customer_codes"] == ["A1"]
    assert january["first_hire_revenue_cents"] == 10000
    assert january["completed_rentals"] == 1
    assert january["revenue_cents"] == 10000
    assert january["returning_customer_revenue_cents"] == 0
    assert january["new_customer_share_percent"] == 100.0
    assert january["cumulative_acquired_customers"] == 1

    # February revenue mixes B1's first hire with A1 returning.
    february = months["2026-02"]
    assert february["acquired_customers"] == 1
    assert february["completed_rentals"] == 2
    assert february["revenue_cents"] == 60000
    assert february["new_customer_revenue_cents"] == 40000
    assert february["returning_customer_revenue_cents"] == 20000
    assert february["new_customer_share_percent"] == 66.67
    assert february["cumulative_acquired_customers"] == 2

    # April has only returning revenue, net of the damage credit.
    april = months["2026-04"]
    assert april["acquired_customers"] == 0
    assert april["average_first_hire_cents"] is None
    assert april["revenue_cents"] == 8000
    assert april["new_customer_share_percent"] == 0.0
    assert april["cumulative_acquired_customers"] == 3

    june = months["2026-06"]
    assert june["acquired_customers"] == 2
    assert june["customer_codes"] == ["B2", "C1"]
    assert june["first_hire_revenue_cents"] == 65000
    assert june["average_first_hire_cents"] == 32500.0
    # E1's still-out hire is not completed revenue.
    assert june["completed_rentals"] == 3
    assert june["revenue_cents"] == 65000
    assert june["cumulative_acquired_customers"] == 6

    july = months["2026-07"]
    assert july["complete"] is False
    assert july["revenue_cents"] == 0
    assert july["new_customer_share_percent"] is None


def test_past_instant_reproduces_that_day(store: Store) -> None:
    _seed(store)
    report = acquisition_report(store, as_of="2026-03-01T09:00:00Z")
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["registered_customers"] == 6
    assert totals["excluded_not_yet_registered_count"] == 5
    # A2 does not convert until 16 March.
    assert totals["acquired_customers"] == 2
    assert totals["conversion_percent"] == 33.33
    assert totals["median_days_to_first_hire"] == 5.25
    assert totals["first_hire_revenue_cents"] == 50000
    assert totals["completed_rentals"] == 3
    assert totals["revenue_cents"] == 70000
    assert totals["new_customer_share_percent"] == 71.43
    assert totals["repeat_customers"] == 1
    assert totals["latest_complete_period"] == "2026-02"
    assert totals["previous_complete_period"] == "2026-01"
    assert totals["growth_percent"] == 0.0
    months = _by_period(report["acquisition_months"])
    assert list(months) == ["2026-01", "2026-02", "2026-03"]
    assert months["2026-03"]["complete"] is False
    assert months["2026-03"]["cumulative_acquired_customers"] == 2


def test_limit_keeps_recent_months_totals_intact(store: Store) -> None:
    _seed(store)
    report = acquisition_report(store, as_of=AS_OF, limit=2)
    assert list(_by_period(report["registration_cohorts"])) == [
        "2026-06",
        "2026-07",
    ]
    assert list(_by_period(report["acquisition_months"])) == [
        "2026-06",
        "2026-07",
    ]
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["registered_customers"] == 10
    assert totals["acquired_customers"] == 6


def test_single_customer_and_rows(store: Store) -> None:
    _seed(store)
    a2 = customer_acquisition(store, "A2", as_of=AS_OF)
    assert a2 == {
        "as_of": AS_OF,
        "customer_code": "A2",
        "status": "acquired",
        "registered_at": "2026-01-15T09:00:00Z",
        "acquired_at": "2026-03-16T09:00:00Z",
        "days_to_first_hire": 60.0,
        "waiting_days": None,
        "first_hire_cents": 30000,
        "completed_rentals": 1,
        "spend_cents": 30000,
        "repeat_customer": False,
    }
    d1 = customer_acquisition(store, "D1", as_of=AS_OF)
    assert d1["status"] == "waiting"
    assert d1["acquired_at"] is None
    assert d1["days_to_first_hire"] is None
    assert d1["waiting_days"] == 6.0
    assert d1["first_hire_cents"] is None

    rows = acquisition_rows(acquisition_report(store, as_of=AS_OF))
    assert len(rows) == 7
    assert rows[0] == {
        "period": "2026-01",
        "complete": True,
        "acquired_customers": 1,
        "first_hire_revenue_cents": 10000,
        "average_first_hire_cents": 10000.0,
        "completed_rentals": 1,
        "revenue_cents": 10000,
        "new_customer_revenue_cents": 10000,
        "returning_customer_revenue_cents": 0,
        "new_customer_share_percent": 100.0,
        "cumulative_acquired_customers": 1,
    }
    assert rows[-1]["period"] == "2026-07"
    assert rows[-1]["cumulative_acquired_customers"] == 6

    with raises_code(NotFoundError, "customer_not_found"):
        customer_acquisition(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        customer_acquisition(store, "FUTURE-REG", as_of=AS_OF)
    with raises_code(ValidationError, "bad_code"):
        customer_acquisition(store, "bad code!", as_of=AS_OF)
    with raises_code(ValidationError, "bad_report"):
        acquisition_rows({"acquisition_months": "nope"})
    with raises_code(ValidationError, "bad_report"):
        acquisition_rows({})


def test_acquired_before_registration_is_shown_not_clamped(store: Store) -> None:
    # Direct database writes only: the first checkout predates the
    # register row. The negative wait is counted and shown.
    x1 = _customer(store, "X1", "2026-02-01T09:00:00Z")
    _rental(store, x1, "2026-01-10T09:00:00Z", "2026-01-12T09:00:00Z", 1000)
    report = acquisition_report(store, as_of=AS_OF)
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["acquired_before_registration_count"] == 1
    assert totals["median_days_to_first_hire"] == -22.0
    assert totals["acquired_within_30_days"] == 0
    single = customer_acquisition(store, "X1", as_of=AS_OF)
    assert single["days_to_first_hire"] == -22.0


def test_offset_text_and_read_only(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    by_offset = acquisition_report(store, as_of="2026-07-01T11:00:00+02:00")
    aware = acquisition_report(store, as_of=datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc))
    assert by_offset == aware == acquisition_report(store, as_of=AS_OF)
    assert audit_count(store) == before


def test_empty_store(store: Store) -> None:
    report = acquisition_report(store, as_of=AS_OF)
    assert report["registration_cohorts"] == []
    assert report["acquisition_months"] == []
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["registered_customers"] == 0
    assert totals["acquired_customers"] == 0
    assert totals["conversion_percent"] is None
    assert totals["median_days_to_first_hire"] is None
    assert totals["average_first_hire_cents"] is None
    assert totals["new_customer_share_percent"] is None
    assert totals["waiting_by_age"] == {
        "within_30_days": 0,
        "31_to_90_days": 0,
        "91_to_365_days": 0,
        "over_365_days": 0,
    }
    assert totals["latest_complete_period"] is None
    assert totals["growth_percent"] is None
    assert acquisition_rows(report) == []


class _OffsetLess(tzinfo):
    """A tzinfo that names no offset: naive in effect."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": -1},
        {"limit": 1001},
        {"limit": True},
    ],
)
def test_limit_validation(store: Store, kwargs: dict[str, object]) -> None:
    with raises_code(ValidationError, "bad_int"):
        acquisition_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]


def test_absurd_limit_and_bad_instants(store: Store) -> None:
    # Refused typed, without rendering the absurd value.
    with raises_code(ValidationError, "bad_int"):
        acquisition_report(store, as_of=AS_OF, limit=10**5000)
    with raises_code(ValidationError, "bad_time"):
        acquisition_report(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        acquisition_report(store, as_of="2026-07-01T09:00:00")
    with raises_code(ValidationError, "bad_time"):
        acquisition_report(store, as_of=datetime(2026, 7, 1, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        acquisition_report(store, as_of=datetime(2026, 7, 1, 9, 0, tzinfo=_OffsetLess()))
    with raises_code(ValidationError, "bad_time"):
        acquisition_report(
            store,
            as_of=datetime(2026, 7, 1, 9, 0, 0, 500000, tzinfo=timezone.utc),
        )


def test_absurd_span_is_refused(store: Store) -> None:
    _customer(store, "OLD-1", "1970-01-01T09:00:00Z")
    with raises_code(ValidationError, "bad_window"):
        acquisition_report(store, as_of=AS_OF)
