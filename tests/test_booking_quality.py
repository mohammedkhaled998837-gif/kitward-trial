"""Booking quality: exact scores, components, bands and groupings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    raises_code,
)
from kitward.booking_quality import (
    booking_quality,
    booking_quality_report,
    booking_quality_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _reservation(
    store: Store,
    customer_id: int,
    lines: list[int],
    *,
    status: str,
    quoted_cents: int,
    created_at: str = "2026-02-01T09:00:00Z",
    starts_at: str = "2026-02-03T09:00:00Z",
    ends_at: str = "2026-02-05T09:00:00Z",
    confirmed_audit: bool = False,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, ?, 50000, ?)",
        (customer_id, starts_at, ends_at, status, quoted_cents, created_at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    for asset_id in lines:
        store.connection.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )
    if confirmed_audit:
        store.connection.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
            "created_at) VALUES ('tester', 'reservation.confirmed', "
            "'reservation', ?, '', '2026-02-01T10:00:00Z')",
            (reservation_id,),
        )
    return reservation_id


def _rental(
    store: Store,
    reservation_id: int,
    *,
    checked_out_at: str,
    returned_at: str | None,
    deposit_held_cents: int = 50000,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
        "returned_at, status, deposit_held_cents, created_at) "
        "VALUES (?, ?, '2026-02-05T09:00:00Z', ?, ?, ?, ?)",
        (
            reservation_id,
            checked_out_at,
            returned_at,
            "returned" if returned_at else "out",
            deposit_held_cents,
            checked_out_at,
        ),
    )
    return int(cursor.lastrowid or 0)


def _charge(store: Store, rental_id: int, kind: str, amount_cents: int) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) "
        "VALUES (?, ?, ?, '2026-02-15T09:00:00Z')",
        (rental_id, kind, amount_cents),
    )


def _payment(
    store: Store, customer_id: int, rental_id: int, kind: str, amount: int, note: str = ""
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
        "note, created_at) VALUES (?, ?, ?, ?, ?, '2026-02-20T09:00:00Z')",
        (customer_id, rental_id, kind, amount, note),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    cust3 = insert_customer(store, "CUST-3", blocked=1)
    insert_customer(store, "CUST-4")

    # 1: perfect returned hire, deposit refunded in full.
    perfect = _reservation(
        store, cust1, [gen], status="fulfilled", quoted_cents=20000, confirmed_audit=True
    )
    rental = _rental(
        store,
        perfect,
        checked_out_at="2026-02-03T09:00:00Z",
        returned_at="2026-02-05T09:00:00Z",
    )
    _charge(store, rental, "rental", 20000)
    _payment(store, cust1, rental, "payment", 20000)
    _payment(store, cust1, rental, "refund", 50000, note="deposit refund")

    # 2: a day late out, two days late back, damage, cleaning, half paid.
    messy = _reservation(
        store, cust1, [saw], status="fulfilled", quoted_cents=20000, confirmed_audit=True
    )
    rental = _rental(
        store,
        messy,
        checked_out_at="2026-02-04T09:00:00Z",
        returned_at="2026-02-07T09:00:00Z",
    )
    _charge(store, rental, "rental", 20000)
    _charge(store, rental, "damage", 5000)
    _charge(store, rental, "cleaning", 1000)
    _payment(store, cust1, rental, "payment", 13000)

    # 3: confirmed then cancelled. 4: still draft.
    _reservation(store, cust2, [gen], status="cancelled", quoted_cents=30000, confirmed_audit=True)
    _reservation(store, cust2, [gen], status="draft", quoted_cents=10000)

    # 5: confirmed pending for a blocked customer, no confirmation audit.
    _reservation(store, cust3, [gen], status="confirmed", quoted_cents=10000)

    # 6: still out, checked out on time, nothing paid yet.
    out = _reservation(
        store, cust1, [gen], status="fulfilled", quoted_cents=20000, confirmed_audit=True
    )
    rental = _rental(store, out, checked_out_at="2026-02-03T09:00:00Z", returned_at=None)
    _charge(store, rental, "rental", 20000)

    # 7: expired with no lines. 8: returned, half cash and half write-off.
    _reservation(store, cust2, [], status="expired", quoted_cents=5000)
    written = _reservation(
        store, cust3, [saw], status="fulfilled", quoted_cents=10000, confirmed_audit=True
    )
    rental = _rental(
        store,
        written,
        checked_out_at="2026-02-03T09:00:00Z",
        returned_at="2026-02-05T09:00:00Z",
        deposit_held_cents=20000,
    )
    _charge(store, rental, "rental", 10000)
    _payment(store, cust3, rental, "payment", 5000)
    _payment(store, cust3, rental, "writeoff", 5000)
    _payment(store, cust3, rental, "refund", 20000, note="Deposit Refund")


def test_exact_scores_components_and_totals(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = booking_quality_report(store, START, END)
    assert audit_count(store) == before  # read-only

    totals = report["totals"]
    assert totals["booking_count"] == 8
    assert totals["mean_score"] == 48.78
    assert totals["median_score"] == 54.61
    assert totals["quoted_weighted_mean_score"] == 50.83
    assert totals["band_counts"] == {
        "excellent": 1,
        "good": 2,
        "fair": 1,
        "poor": 1,
        "critical": 3,
    }
    assert totals["perfect_count"] == 1
    assert totals["provisional_count"] == 3
    assert totals["quoted_cents"] == 125000
    assert totals["billed_cents"] == 76000
    assert totals["cash_cents"] == 38000
    assert totals["writeoff_cents"] == 5000
    assert totals["outstanding_cents"] == 33000
    assert totals["damage_cents"] == 5000
    assert totals["cleaning_cents"] == 1000
    assert totals["returned_deposit_outstanding_cents"] == 50000
    assert totals["at_risk_count"] == 4
    assert totals["at_risk_quoted_cents"] == 55000
    assert totals["missing_confirmation_audit_count"] == 1
    assert totals["worst_reservation_id"] == 3
    assert totals["worst_score"] == 0.0

    components = report["components"]
    assert components["completion"] == {
        "applicable_count": 8,
        "earned_points": 126.0,
        "max_points": 240,
        "percent": 52.5,
    }
    assert components["checkout_punctuality"]["earned_points"] == 35.22
    assert components["checkout_punctuality"]["percent"] == 88.04
    assert components["return_punctuality"]["percent"] == 66.67
    assert components["condition"]["percent"] == 90.0
    assert components["settlement"]["percent"] == 58.33
    assert components["quote_accuracy"]["percent"] == 100.0

    # Worst first: score ascending, quoted descending inside a tie.
    assert [b["reservation_id"] for b in report["bookings"]] == [3, 7, 4, 5, 2, 6, 8, 1]
    by_id = {b["reservation_id"]: b for b in report["bookings"]}
    assert by_id[1]["score"] == 100.0 and by_id[1]["band"] == "excellent"
    assert by_id[1]["reasons"] == []
    messy = by_id[2]
    assert messy["score"] == 69.22 and messy["band"] == "fair"
    assert messy["components"]["checkout_punctuality"] == {"earned": 5.22, "max": 10}
    assert messy["components"]["return_punctuality"] == {"earned": 0.0, "max": 10}
    assert messy["components"]["condition"] == {"earned": 14.0, "max": 20}
    assert messy["components"]["settlement"] == {"earned": 10.0, "max": 20}
    assert messy["checkout_delay_seconds"] == 86400
    assert messy["return_late_seconds"] == 172800
    assert messy["outstanding_cents"] == 13000
    assert messy["reasons"] == [
        "late_checkout",
        "late_return",
        "damage_charges",
        "cleaning_charges",
        "unpaid_balance",
        "deposit_not_refunded",
    ]
    assert by_id[3]["score"] == 0.0 and by_id[3]["reasons"] == ["cancelled"]
    assert by_id[4]["score"] == 20.0 and by_id[4]["provisional"] is True
    assert by_id[5]["score"] == 40.0 and by_id[5]["band"] == "poor"
    assert by_id[5]["reasons"] == [
        "confirmed_pending",
        "blocked_customer",
        "missing_confirmation_audit",
    ]
    # Still out renormalises over completion, checkout and quote only.
    assert by_id[6]["score"] == 76.0 and by_id[6]["band"] == "good"
    assert by_id[6]["components"]["condition"] is None
    assert by_id[6]["components"]["settlement"] is None
    assert by_id[7]["depot_code"] is None
    assert by_id[7]["reasons"] == ["expired", "no_lines"]
    # Write-off halves the settlement component; it is never cash.
    assert by_id[8]["score"] == 85.0
    assert by_id[8]["components"]["settlement"] == {"earned": 5.0, "max": 20}
    assert by_id[8]["reasons"] == ["writeoff", "blocked_customer"]


def test_groupings_reconcile(store: Store) -> None:
    _seed(store)
    report = booking_quality_report(store, START, END)
    customers = report["by_customer"]
    assert [row["customer_code"] for row in customers] == ["CUST-2", "CUST-3", "CUST-1"]
    assert [row["mean_score"] for row in customers] == [6.67, 62.5, 81.74]
    assert sum(row["booking_count"] for row in customers) == 8
    assert sum(row["quoted_cents"] for row in customers) == 125000

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["booking_count"] == 5
    assert depots["NORTH"]["mean_score"] == 47.2
    assert depots["SOUTH"]["booking_count"] == 2
    assert depots["SOUTH"]["mean_score"] == 77.11
    assert depots["unattributed"]["booking_count"] == 1
    assert sum(row["quoted_cents"] for row in depots.values()) == 125000
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["booking_count"] == 5
    assert categories["LIFT"]["booking_count"] == 2
    assert report["by_created_month"] == [
        {**report["by_created_month"][0], "month": "2026-02", "booking_count": 8}
    ]


def test_filters_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    only = booking_quality_report(store, START, END, customer_code="CUST-1")
    assert only["totals"]["booking_count"] == 3
    assert only["totals"]["mean_score"] == 81.74
    south = booking_quality_report(store, START, END, depot_code="SOUTH")
    assert south["totals"]["booking_count"] == 2
    lift = booking_quality_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["booking_count"] == 2

    limited = booking_quality_report(store, START, END, limit=2)
    assert [b["reservation_id"] for b in limited["bookings"]] == [3, 7]
    assert limited["truncated"] is True
    assert limited["totals"]["booking_count"] == 8  # totals cover everyone

    single = booking_quality(store, 2)
    assert single["score"] == 69.22 and single["customer_code"] == "CUST-1"
    with raises_code(NotFoundError, "reservation_not_found"):
        booking_quality(store, 9999)
    for absurd in (10**5000, True, 0, -1):
        with raises_code(ValidationError, "bad_int"):
            booking_quality(store, absurd)  # type: ignore[arg-type]

    rows = booking_quality_rows(limited)
    assert [row["reservation_id"] for row in rows] == [3, 7]
    assert rows[0]["reasons"] == "cancelled"
    assert rows[1]["reasons"] == "expired,no_lines"
    for foreign in ({}, [], {"bookings": "nope"}, {"bookings": [{"x": 1}]}):
        with raises_code(ValidationError, "bad_report"):
            booking_quality_rows(foreign)  # type: ignore[arg-type]


def test_grace_boundary_and_offset_equivalence(store: Store) -> None:
    _seed(store)
    offset = booking_quality_report(store, "2026-02-01T02:00:00+02:00", END)
    assert offset["totals"]["booking_count"] == 8
    assert offset["starts_at"] == "2026-02-01T00:00:00Z"


def test_empty_store(store: Store) -> None:
    report = booking_quality_report(store, START, END)
    totals = report["totals"]
    assert totals["booking_count"] == 0
    assert totals["mean_score"] is None
    assert totals["median_score"] is None
    assert totals["band_counts"] == {
        "excellent": 0,
        "good": 0,
        "fair": 0,
        "poor": 0,
        "critical": 0,
    }
    assert totals["worst_reservation_id"] is None
    assert report["components"]["completion"]["percent"] is None
    assert report["bookings"] == [] and report["truncated"] is False


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None


def test_validation_matrix(store: Store) -> None:
    _seed(store)
    with raises_code(ValidationError, "bad_window"):
        booking_quality_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        booking_quality_report(store, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        booking_quality_report(store, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        booking_quality_report(store, datetime(2026, 2, 1), END)
    with raises_code(ValidationError, "bad_time"):
        booking_quality_report(store, datetime(2026, 2, 1, tzinfo=_OffsetLess()), END)
    with raises_code(ValidationError, "bad_time"):
        booking_quality_report(store, 10**5000, END)  # type: ignore[arg-type]
    for limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            booking_quality_report(store, START, END, limit=limit)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "customer_not_found"):
        booking_quality_report(store, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        booking_quality_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        booking_quality_report(store, START, END, category_code="NOPE")


@pytest.mark.parametrize("delay_hours,expected", [(2, 10.0), (48, 0.0)])
def test_punctuality_boundaries(store: Store, delay_hours: int, expected: float) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    customer = insert_customer(store, "CUST-1")
    checkout = datetime(2026, 2, 3, 9, tzinfo=timezone.utc) + timedelta(hours=delay_hours)
    reservation = _reservation(
        store,
        customer,
        [asset],
        status="fulfilled",
        quoted_cents=10000,
        confirmed_audit=True,
    )
    rental = _rental(
        store,
        reservation,
        checked_out_at=checkout.strftime("%Y-%m-%dT%H:%M:%SZ"),
        returned_at="2026-02-05T11:00:00Z",
    )
    _charge(store, rental, "rental", 10000)
    _payment(store, customer, rental, "payment", 10000)
    single = booking_quality(store, reservation)
    assert single["components"]["checkout_punctuality"]["earned"] == expected
    # Return exactly at the two-hour grace keeps full points.
    assert single["components"]["return_punctuality"] == {"earned": 10.0, "max": 10}
