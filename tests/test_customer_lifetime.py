"""Customer lifetime value, exact from charges, cash and cohorts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.customer_lifetime import customer_lifetime, lifetime_report, lifetime_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _customer(store: Store, code: str, *, registered_at: str = "2024-01-01T09:00:00Z") -> int:
    customer_id = insert_customer(store, code)
    store.connection.execute(
        "UPDATE customers SET created_at = ? WHERE id = ?", (registered_at, customer_id)
    )
    return customer_id


def _rental(
    store: Store,
    customer_id: int,
    checked_out_at: str,
    returned_at: str | None,
    charges: list[tuple[str, int, str]],
    *,
    deposit_held_cents: int = 0,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
        (customer_id, checked_out_at, returned_at or "2026-07-08T09:00:00Z", checked_out_at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            reservation_id,
            checked_out_at,
            returned_at or "2026-07-08T09:00:00Z",
            returned_at,
            "returned" if returned_at else "out",
            deposit_held_cents,
            checked_out_at,
        ),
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
    big = _customer(store, "BIG-1")
    first = _rental(
        store,
        big,
        "2024-07-01T09:00:00Z",
        "2024-07-03T09:00:00Z",
        [("rental", 40000, "2024-07-01T09:00:00Z")],
        deposit_held_cents=10000,
    )
    _rental(
        store,
        big,
        "2025-07-01T09:00:00Z",
        "2025-07-03T09:00:00Z",
        [("rental", 60000, "2025-07-01T09:00:00Z")],
        deposit_held_cents=10000,
    )
    _rental(
        store,
        big,
        "2026-06-01T09:00:00Z",
        "2026-06-03T09:00:00Z",
        [("rental", 90000, "2026-06-01T09:00:00Z"), ("damage", -10001, "2026-06-03T09:00:00Z")],
        deposit_held_cents=10000,
    )
    # After the evaluation instant: invisible to value and cash.
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'other', 999999, '', '2026-07-02T09:00:00Z')",
        (first,),
    )
    _payment(store, big, "payment", 150000, "2026-06-04T09:00:00Z")
    _payment(store, big, "refund", 5000, "2026-06-05T09:00:00Z", "goodwill")
    _payment(store, big, "writeoff", 10000, "2026-06-06T09:00:00Z")
    _payment(store, big, "deposit", 30000, "2024-07-01T09:00:00Z")
    _payment(store, big, "refund", 20000, "2026-06-07T09:00:00Z", "Deposit refund returned")
    _payment(store, big, "payment", 888888, "2026-07-02T09:00:00Z")

    mid = _customer(store, "MID-1")
    _rental(
        store,
        mid,
        "2025-01-01T09:00:00Z",
        "2025-01-03T09:00:00Z",
        [("rental", 30000, "2025-01-01T09:00:00Z")],
    )
    _rental(
        store,
        mid,
        "2026-01-01T09:00:00Z",
        "2026-01-03T09:00:00Z",
        [("rental", 30000, "2026-01-01T09:00:00Z")],
    )
    _payment(store, mid, "payment", 60000, "2026-01-04T09:00:00Z")

    small = _customer(store, "SMALL-1")
    _rental(
        store,
        small,
        "2026-06-15T09:00:00Z",
        None,
        [("rental", 10001, "2026-06-15T09:00:00Z")],
        deposit_held_cents=5000,
    )

    negative = _customer(store, "NEG-1")
    _rental(
        store,
        negative,
        "2026-02-01T09:00:00Z",
        "2026-02-03T09:00:00Z",
        [("rental", 5000, "2026-02-01T09:00:00Z"), ("damage", -15000, "2026-02-03T09:00:00Z")],
    )

    zero = _customer(store, "ZERO-1")
    _rental(
        store,
        zero,
        "2025-06-01T09:00:00Z",
        "2025-06-03T09:00:00Z",
        [("rental", 5000, "2025-06-01T09:00:00Z"), ("other", -5000, "2025-06-03T09:00:00Z")],
    )

    never = _customer(store, "NEVER-1")
    _payment(store, never, "payment", 1000, "2026-06-01T09:00:00Z")

    future = _customer(store, "FUTURE-1", registered_at="2026-07-02T09:00:00Z")
    _rental(
        store,
        future,
        "2026-07-02T09:00:00Z",
        "2026-07-03T09:00:00Z",
        [("rental", 777777, "2026-07-02T09:00:00Z")],
    )


def _by_code(report: dict[str, object]) -> dict[str, dict[str, object]]:
    customers = report["customers"]
    assert isinstance(customers, list)
    return {str(row["customer_code"]): row for row in customers}


def test_lifetime_values_cash_bands_and_totals_are_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = lifetime_report(store, as_of=AS_OF)
    assert audit_count(store) == before
    rows = _by_code(report)

    assert report["as_of"] == AS_OF
    assert report["trailing_365_days_starts_after"] == "2025-07-01T09:00:00Z"
    assert report["prior_365_days_starts_after"] == "2024-07-01T09:00:00Z"
    assert [row["customer_code"] for row in report["customers"]] == [  # type: ignore[union-attr]
        "BIG-1",
        "MID-1",
        "SMALL-1",
        "ZERO-1",
        "NEVER-1",
        "NEG-1",
    ]

    big = rows["BIG-1"]
    assert big["rank"] == 1
    assert big["gross_cents"] == 190000
    assert big["credits_cents"] == 10001
    assert big["historical_value_cents"] == 179999
    assert big["rental_cents"] == 190000
    assert big["damage_cents"] == -10001
    assert big["value_share_percent"] == 75.0
    assert big["value_band"] == "champion"
    assert big["average_value_per_rental_cents"] == 60000
    assert big["tenure_seconds"] == 730 * 86400
    assert big["annualized_historical_value_cents"] == 90000
    # The charge exactly on the trailing boundary belongs to the prior
    # year; the one exactly on the prior boundary belongs to neither.
    assert big["trailing_365_days_cents"] == 79999
    assert big["prior_365_days_cents"] == 60000
    assert big["growth_percent"] == 33.33
    assert big["monthly_run_rate_cents"] == 6667
    assert big["projected_next_365_days_cents"] == 79999
    assert big["projected_total_value_cents"] == 259998
    assert big["cash_collected_cents"] == 145000
    assert big["settlement_cents"] == 155000
    assert big["balance_cents"] == 24999
    assert big["collection_percent"] == 80.56
    assert big["settlement_percent"] == 86.11
    assert big["deposit_custody_cents"] == 10000
    assert big["retained_trailing_365_days"] is True
    assert big["recency_days"] == 28

    mid = rows["MID-1"]
    assert mid["historical_value_cents"] == 60000
    assert mid["value_share_percent"] == 25.0
    assert mid["trailing_365_days_cents"] == 30000
    assert mid["prior_365_days_cents"] == 30000
    assert mid["growth_percent"] == 0.0
    assert mid["annualized_historical_value_cents"] == 40110
    assert mid["balance_cents"] == 0
    assert mid["collection_percent"] == 100.0

    small = rows["SMALL-1"]
    assert small["value_band"] == "regular"
    assert small["value_share_percent"] == 4.17
    assert small["rentals_out"] == 1
    assert small["retained_trailing_365_days"] is True
    assert small["deposit_custody_cents"] == 5000

    negative = rows["NEG-1"]
    assert negative["historical_value_cents"] == -10000
    assert negative["value_band"] == "negative_value"
    assert negative["projected_next_365_days_cents"] == -10000
    assert negative["collection_percent"] is None
    assert negative["growth_percent"] is None

    zero = rows["ZERO-1"]
    assert zero["value_band"] == "zero_value"
    assert zero["growth_percent"] is None
    assert zero["retained_trailing_365_days"] is False

    never = rows["NEVER-1"]
    assert never["value_band"] == "never_rented"
    assert never["historical_value_cents"] == 0
    assert never["cash_collected_cents"] == 1000
    assert never["balance_cents"] == -1000
    assert never["average_value_per_rental_cents"] is None
    assert never["tenure_seconds"] is None

    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 6
    assert totals["rented_customer_count"] == 5
    assert totals["never_rented_customer_count"] == 1
    assert totals["excluded_future_customer_count"] == 1
    assert totals["repeat_customer_count"] == 2
    assert totals["repeat_customer_percent"] == 40.0
    assert totals["retained_customer_count"] == 4
    assert totals["retention_percent"] == 80.0
    assert totals["rental_count"] == 8
    assert totals["completed_rentals"] == 7
    assert totals["charge_count"] == 11
    assert totals["gross_cents"] == 270001
    assert totals["credits_cents"] == 30001
    assert totals["historical_value_cents"] == 240000
    assert totals["average_historical_value_cents"] == 48000
    assert totals["median_historical_value_cents"] == 10001
    assert totals["top_customer_share_percent"] == 75.0
    # Above 100 because the sixth-ranked customer is negative.
    assert totals["top_five_share_percent"] == 104.17
    assert totals["trailing_365_days_cents"] == 110000
    assert totals["prior_365_days_cents"] == 90000
    assert totals["growth_percent"] == 22.22
    assert totals["projected_total_value_cents"] == 350000
    assert totals["cash_collected_cents"] == 206000
    assert totals["settlement_cents"] == 216000
    assert totals["balance_cents"] == 24000
    assert totals["collection_percent"] == 85.83
    assert totals["settlement_percent"] == 90.0
    assert totals["deposit_custody_cents"] == 15000
    assert totals["band_counts"] == {
        "champion": 2,
        "core": 0,
        "regular": 1,
        "occasional": 0,
        "zero_value": 1,
        "negative_value": 1,
        "unranked_value": 0,
        "never_rented": 1,
    }


def test_cohorts_reconcile_with_customers(store: Store) -> None:
    _seed(store)
    report = lifetime_report(store, as_of=AS_OF)
    cohorts = report["cohorts"]
    assert isinstance(cohorts, list)
    assert [row["cohort_year"] for row in cohorts] == [2024, 2025, 2026]
    assert cohorts[0]["customer_count"] == 1
    assert cohorts[0]["retention_percent"] == 100.0
    assert cohorts[0]["historical_value_cents"] == 179999
    assert cohorts[1]["customer_count"] == 2
    assert cohorts[1]["retained_customer_count"] == 1
    assert cohorts[1]["retention_percent"] == 50.0
    assert cohorts[1]["historical_value_cents"] == 60000
    assert cohorts[1]["average_historical_value_cents"] == 30000
    assert cohorts[1]["rental_count"] == 3
    assert cohorts[2]["customer_count"] == 2
    assert cohorts[2]["historical_value_cents"] == 1
    assert cohorts[2]["average_historical_value_cents"] == 1
    assert cohorts[2]["trailing_365_days_cents"] == 1
    assert cohorts[2]["balance_cents"] == 1
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert sum(row["historical_value_cents"] for row in cohorts) == totals["historical_value_cents"]


def test_past_instant_reproduces_that_days_values(store: Store) -> None:
    _seed(store)
    report = lifetime_report(store, as_of="2025-07-01T09:00:00Z")
    rows = _by_code(report)
    assert rows["BIG-1"]["historical_value_cents"] == 100000
    assert rows["BIG-1"]["trailing_365_days_cents"] == 60000
    assert rows["BIG-1"]["prior_365_days_cents"] == 40000
    assert rows["BIG-1"]["growth_percent"] == 50.0
    assert rows["MID-1"]["historical_value_cents"] == 30000
    assert rows["SMALL-1"]["rental_count"] == 0
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["historical_value_cents"] == 130000


def test_single_limit_and_rows_keep_fleet_context(store: Store) -> None:
    _seed(store)
    single = customer_lifetime(store, "MID-1", as_of=AS_OF)
    assert single["rank"] == 2
    assert single["value_share_percent"] == 25.0
    assert single["as_of"] == AS_OF

    limited = lifetime_report(store, as_of=AS_OF, limit=2)
    assert [row["customer_code"] for row in limited["customers"]] == ["BIG-1", "MID-1"]  # type: ignore[union-attr]
    assert limited["truncated"] is True
    totals = limited["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 6

    selected = lifetime_report(store, as_of=AS_OF, customer_code="NEG-1")
    assert selected["customer_count"] == 1
    rows = lifetime_rows(selected)
    assert rows[0]["customer_code"] == "NEG-1"
    assert rows[0]["rank"] == 6


def test_offset_instant_and_charge_at_as_of_are_included(store: Store) -> None:
    customer = _customer(store, "EDGE-1")
    _rental(
        store,
        customer,
        "2026-06-30T09:00:00Z",
        "2026-07-01T09:00:00Z",
        [("rental", 12345, AS_OF)],
    )
    report = lifetime_report(store, as_of="2026-07-01T11:00:00+02:00")
    assert report["as_of"] == AS_OF
    rows = _by_code(report)
    assert rows["EDGE-1"]["historical_value_cents"] == 12345
    assert rows["EDGE-1"]["trailing_365_days_cents"] == 12345
    assert rows["EDGE-1"]["recency_days"] == 0


def test_non_positive_total_leaves_positive_value_unranked(store: Store) -> None:
    positive = _customer(store, "POS-1")
    _rental(
        store,
        positive,
        "2026-06-01T09:00:00Z",
        "2026-06-02T09:00:00Z",
        [("rental", 5000, "2026-06-01T09:00:00Z")],
    )
    negative = _customer(store, "NEG-1")
    _rental(
        store,
        negative,
        "2026-06-01T09:00:00Z",
        "2026-06-02T09:00:00Z",
        [("damage", -9000, "2026-06-01T09:00:00Z")],
    )
    report = lifetime_report(store, as_of=AS_OF)
    rows = _by_code(report)
    assert rows["POS-1"]["value_band"] == "unranked_value"
    assert rows["POS-1"]["value_share_percent"] is None
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["historical_value_cents"] == -4000
    assert totals["top_customer_share_percent"] is None


def test_empty_store(store: Store) -> None:
    report = lifetime_report(store, as_of=AS_OF)
    assert report["customers"] == []
    assert report["cohorts"] == []
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["historical_value_cents"] == 0
    assert totals["average_historical_value_cents"] is None
    assert totals["median_historical_value_cents"] is None
    assert totals["retention_percent"] is None


def test_validation_matrix(store: Store) -> None:
    _seed(store)
    with raises_code(ValidationError, "bad_time"):
        lifetime_report(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        lifetime_report(store, as_of=datetime(2026, 7, 1, 9, 0, 0))
    with raises_code(ValidationError, "bad_time"):
        lifetime_report(store, as_of=datetime(2026, 7, 1, 9, 0, 0, 1, tzinfo=timezone.utc))
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            lifetime_report(store, as_of=AS_OF, limit=bad_limit)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "customer_not_found"):
        customer_lifetime(store, "NOPE-1", as_of=AS_OF)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_lifetime(store, "FUTURE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_report"):
        lifetime_rows({"customers": [{"customer_code": "X-1"}]})
    with raises_code(ValidationError, "bad_report"):
        lifetime_rows({})


def test_aware_datetime_as_of(store: Store) -> None:
    _seed(store)
    moment = datetime(2026, 7, 1, 9, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=0)
    report = lifetime_report(store, as_of=moment)
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["historical_value_cents"] == 240000


@pytest.mark.parametrize("code", ["BIG-1", "NEVER-1"])
def test_single_customer_matches_report_row(store: Store, code: str) -> None:
    _seed(store)
    report = lifetime_report(store, as_of=AS_OF)
    single = customer_lifetime(store, code, as_of=AS_OF)
    row = _by_code(report)[code]
    assert {key: single[key] for key in row} == row
