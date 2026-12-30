"""Late return analytics: exact cohort, grace, money and groupings."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.late_return_analytics import (
    customer_late_returns,
    late_return_report,
    late_return_rows,
)
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-03-01T00:00:00Z"
CREATED = "2025-12-01T09:00:00Z"


def _rental(
    store: Store,
    rental_id: int,
    customer_id: int,
    lines: list[tuple[int, int]],
    *,
    due_at: str,
    returned_at: str | None,
) -> None:
    """One fulfilled reservation, its lines and its rental.

    ``lines`` pairs asset id with the snapshotted daily rate.
    ``returned_at=None`` leaves the rental still out.
    """
    status = "returned" if returned_at else "out"
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)",
            (rental_id, customer_id, CREATED, due_at, CREATED),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, ?, 50000)",
            [(rental_id, asset_id, rate) for asset_id, rate in lines],
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 50000, ?)",
            (rental_id, rental_id, CREATED, due_at, returned_at, status, CREATED),
        )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    drill = insert_asset(store, "DRILL-1", north, lift)
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    cust3 = insert_customer(store, "CUST-3", blocked=1)

    # Early by one hour.
    _rental(
        store,
        1,
        cust1,
        [(gen, 10000)],
        due_at="2026-01-05T09:00:00Z",
        returned_at="2026-01-05T08:00:00Z",
    )
    # Ninety minutes late, inside the two-hour grace: no late day.
    _rental(
        store,
        2,
        cust1,
        [(gen, 10000)],
        due_at="2026-01-10T09:00:00Z",
        returned_at="2026-01-10T10:30:00Z",
    )
    # 26 hours over: exactly one billable day past grace.
    _rental(
        store,
        3,
        cust1,
        [(gen, 10000)],
        due_at="2026-01-15T09:00:00Z",
        returned_at="2026-01-16T11:00:00Z",
    )
    insert_charge(store, 3, "late", 10000, "2026-01-16T11:00:00Z")
    # Three days and three hours over: four billable days, part waived.
    _rental(
        store,
        4,
        cust1,
        [(saw, 5000)],
        due_at="2026-01-20T09:00:00Z",
        returned_at="2026-01-23T12:00:00Z",
    )
    insert_charge(store, 4, "late", 15000, "2026-01-23T12:00:00Z")
    # Back exactly at grace end on a two-asset hire: still on time.
    _rental(
        store,
        5,
        cust2,
        [(gen, 10000), (drill, 3000)],
        due_at="2026-02-02T09:00:00Z",
        returned_at="2026-02-02T11:00:00Z",
    )
    # One second into the second billable day; extra charged by hand.
    _rental(
        store,
        6,
        cust2,
        [(saw, 5000)],
        due_at="2026-02-10T09:00:00Z",
        returned_at="2026-02-11T11:00:01Z",
    )
    insert_charge(store, 6, "late", 12000, "2026-02-11T11:00:01Z")
    # Returned after the window: never in the cohort.
    _rental(
        store,
        7,
        cust3,
        [(saw, 5000)],
        due_at="2026-02-15T09:00:00Z",
        returned_at="2026-03-05T09:00:00Z",
    )
    insert_charge(store, 7, "late", 99999, "2026-03-05T09:00:00Z")
    # Returned exactly at the window start: included, one day late.
    _rental(store, 8, cust2, [(gen, 10000)], due_at="2025-12-31T09:00:00Z", returned_at=START)
    insert_charge(store, 8, "late", 10000, START)
    # Still out and overdue at the window end; still out and not due.
    _rental(store, 9, cust3, [(gen, 10000)], due_at="2026-02-25T09:00:00Z", returned_at=None)
    _rental(store, 10, cust1, [(gen, 10000)], due_at="2026-03-05T09:00:00Z", returned_at=None)
    # Returned exactly at the window end: excluded (half-open).
    _rental(store, 11, cust1, [(gen, 10000)], due_at="2026-02-27T09:00:00Z", returned_at=END)


def test_totals_buckets_and_money_are_exact(store: Store) -> None:
    _seed(store)
    report = late_return_report(store, START, END)
    assert report["grace_seconds"] == 7200
    totals = report["totals"]
    assert totals["returned_count"] == 7
    assert totals["late_count"] == 4
    assert totals["on_time_count"] == 3
    assert totals["within_grace_count"] == 2
    assert totals["late_rate_percent"] == 57.14
    assert totals["total_late_days"] == 8
    assert totals["total_late_seconds"] == 523801
    assert totals["mean_late_seconds"] == 127800.25
    assert totals["median_late_seconds"] == 93600.5
    assert totals["max_late_seconds"] == 270000
    assert totals["max_late_days"] == 4
    assert totals["late_charged_cents"] == 47000
    assert totals["late_expected_cents"] == 50000
    assert totals["late_variance_cents"] == -3000
    assert totals["early_count"] == 1
    assert totals["total_early_seconds"] == 3600
    assert totals["unattributed_rentals"] == 0

    buckets = {row["bucket"]: row for row in report["buckets"]}
    assert buckets["on_time"]["returned_count"] == 3
    assert buckets["on_time"]["share_percent"] == 42.86
    assert buckets["days_1"]["returned_count"] == 2
    assert buckets["days_1"]["total_late_days"] == 2
    assert buckets["days_1"]["late_charged_cents"] == 20000
    assert buckets["days_2_to_3"]["returned_count"] == 1
    assert buckets["days_2_to_3"]["late_charged_cents"] == 12000
    assert buckets["days_4_to_7"]["returned_count"] == 1
    assert buckets["days_4_to_7"]["total_late_days"] == 4
    assert buckets["days_8_to_14"]["returned_count"] == 0
    assert buckets["days_15_plus"]["returned_count"] == 0
    assert sum(row["returned_count"] for row in report["buckets"]) == 7


def test_customers_ranking_and_repeat_offenders(store: Store) -> None:
    _seed(store)
    report = late_return_report(store, START, END)
    assert report["customer_count"] == 2
    first, second = report["by_customer"]
    # Equal late counts: more late days ranks first.
    assert first["customer_code"] == "CUST-1"
    assert first["returned_count"] == 4
    assert first["late_count"] == 2
    assert first["late_rate_percent"] == 50.0
    assert first["total_late_days"] == 5
    assert first["late_charged_cents"] == 25000
    assert first["late_expected_cents"] == 30000
    assert first["late_variance_cents"] == -5000
    assert second["customer_code"] == "CUST-2"
    assert second["returned_count"] == 3
    assert second["late_rate_percent"] == 66.67
    assert second["total_late_days"] == 3
    assert second["late_variance_cents"] == 2000
    assert report["repeat_offender_count"] == 2
    assert [row["customer_code"] for row in report["repeat_offenders"]] == [
        "CUST-1",
        "CUST-2",
    ]
    # Groupings reconcile back to the cohort.
    for key in ("by_customer", "by_depot", "by_category", "by_month", "by_weekday"):
        assert sum(row["returned_count"] for row in report[key]) == 7, key
        assert sum(row["late_charged_cents"] for row in report[key]) == 47000, key


def test_depot_category_month_weekday_views(store: Store) -> None:
    _seed(store)
    report = late_return_report(store, START, END)
    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["returned_count"] == 5
    assert depots["NORTH"]["late_count"] == 2
    assert depots["SOUTH"]["returned_count"] == 2
    assert depots["SOUTH"]["late_rate_percent"] == 100.0
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["returned_count"] == 4
    # The two-asset hire attributes to DRILL-1's category (first line
    # by depot then asset code), so LIFT holds it.
    assert categories["LIFT"]["returned_count"] == 3
    assert categories["LIFT"]["late_count"] == 2
    months = {row["month"]: row for row in report["by_month"]}
    assert list(months) == ["2026-01", "2026-02"]
    assert months["2026-01"]["returned_count"] == 5
    assert months["2026-01"]["late_count"] == 3
    assert months["2026-01"]["late_rate_percent"] == 60.0
    assert months["2026-02"]["returned_count"] == 2
    assert months["2026-02"]["late_rate_percent"] == 50.0
    weekdays = {row["weekday"]: row["returned_count"] for row in report["by_weekday"]}
    assert weekdays == {
        "monday": 2,
        "tuesday": 0,
        "wednesday": 1,
        "thursday": 1,
        "friday": 2,
        "saturday": 1,
        "sunday": 0,
    }


def test_worst_returns_and_still_out_overdue(store: Store) -> None:
    _seed(store)
    report = late_return_report(store, START, END)
    assert [row["rental_id"] for row in report["worst_returns"]] == [4, 6, 3, 8]
    worst = report["worst_returns"][0]
    assert worst["customer_code"] == "CUST-1"
    assert worst["asset_codes"] == ["SAW-1"]
    assert worst["late_seconds"] == 270000
    assert worst["late_days"] == 4
    overdue = report["still_out_overdue"]
    assert overdue["as_of"] == END
    assert overdue["count"] == 1
    assert overdue["billable_count"] == 1
    assert overdue["total_overdue_seconds"] == 313200
    assert overdue["max_overdue_seconds"] == 313200
    assert overdue["rentals"][0]["rental_id"] == 9
    assert overdue["rentals"][0]["customer_code"] == "CUST-3"
    assert overdue["rentals"][0]["late_days"] == 4


def test_filters_limit_and_single_customer(store: Store) -> None:
    _seed(store)
    by_customer = late_return_report(store, START, END, customer_code="CUST-2")
    assert by_customer["totals"]["returned_count"] == 3
    assert by_customer["totals"]["late_charged_cents"] == 22000
    by_depot = late_return_report(store, START, END, depot_code="SOUTH")
    assert by_depot["totals"]["returned_count"] == 2
    assert by_depot["totals"]["late_rate_percent"] == 100.0
    by_category = late_return_report(store, START, END, category_code="LIFT")
    assert by_category["totals"]["returned_count"] == 3

    limited = late_return_report(store, START, END, limit=1)
    assert len(limited["by_customer"]) == 1
    assert limited["customer_count"] == 2
    assert limited["totals"]["returned_count"] == 7

    row = customer_late_returns(store, "CUST-1", START, END)
    assert row["late_count"] == 2
    assert row["starts_at"] == START
    # Known customer, no returns in the window: an honest zero row.
    quiet = customer_late_returns(store, "CUST-3", START, END)
    assert quiet["returned_count"] == 0
    assert quiet["late_rate_percent"] is None
    assert quiet["blocked"] is True
    with raises_code(NotFoundError, "customer_not_found"):
        customer_late_returns(store, "NOPE-1", START, END)


def test_rows_flatten_exactly(store: Store) -> None:
    _seed(store)
    rows = late_return_rows(late_return_report(store, START, END))
    assert rows == [
        {
            "customer_code": "CUST-1",
            "returned_count": 4,
            "late_count": 2,
            "late_rate_percent": 50.0,
            "total_late_days": 5,
            "max_late_seconds": 270000,
            "late_charged_cents": 25000,
            "late_expected_cents": 30000,
            "late_variance_cents": -5000,
        },
        {
            "customer_code": "CUST-2",
            "returned_count": 3,
            "late_count": 2,
            "late_rate_percent": 66.67,
            "total_late_days": 3,
            "max_late_seconds": 93601,
            "late_charged_cents": 22000,
            "late_expected_cents": 20000,
            "late_variance_cents": 2000,
        },
    ]
    with raises_code(ValidationError, "bad_report"):
        late_return_rows({"by_customer": "nope"})
    with raises_code(ValidationError, "bad_report"):
        late_return_rows({})


def test_empty_store_offset_and_read_only(store: Store) -> None:
    before = audit_count(store)
    report = late_return_report(store, START, END)
    assert report["totals"]["returned_count"] == 0
    assert report["totals"]["late_rate_percent"] is None
    assert report["totals"]["mean_late_seconds"] is None
    assert report["by_customer"] == []
    assert report["still_out_overdue"]["count"] == 0
    assert [row["month"] for row in report["by_month"]] == ["2026-01", "2026-02"]
    assert audit_count(store) == before

    _seed(store)
    offset = late_return_report(store, "2026-01-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00")
    assert offset["totals"] == late_return_report(store, START, END)["totals"]
    aware = late_return_report(
        store,
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 3, 1, tzinfo=timezone.utc),
    )
    assert aware["totals"]["returned_count"] == 7


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"starts_at": END, "ends_at": START}, "bad_window"),
        ({"starts_at": START, "ends_at": START}, "bad_window"),
        ({"starts_at": "2026-01-01T00:00:00.500Z", "ends_at": END}, "bad_time"),
        ({"starts_at": "2026-01-01T00:00:00", "ends_at": END}, "bad_time"),
        ({"starts_at": START, "ends_at": END, "limit": 0}, "bad_int"),
        ({"starts_at": START, "ends_at": END, "limit": 10**5000}, "bad_int"),
        ({"starts_at": START, "ends_at": END, "limit": True}, "bad_int"),
    ],
)
def test_validation_matrix(store: Store, kwargs: dict, code: str) -> None:
    _seed(store)
    with raises_code(ValidationError, code):
        late_return_report(store, **kwargs)


def test_unknown_filters_are_typed(store: Store) -> None:
    _seed(store)
    with raises_code(NotFoundError, "customer_not_found"):
        late_return_report(store, START, END, customer_code="NOPE-1")
    with raises_code(NotFoundError, "depot_not_found"):
        late_return_report(store, START, END, depot_code="NOPE-1")
    with raises_code(NotFoundError, "category_not_found"):
        late_return_report(store, START, END, category_code="NOPE-1")
