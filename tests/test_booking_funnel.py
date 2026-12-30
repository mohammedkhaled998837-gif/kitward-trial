"""Booking funnel: exact stages, outcomes, value and timing."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    raises_code,
)
from kitward.booking_funnel import customer_funnel, funnel_report, funnel_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _reservation(
    store: Store,
    customer_id: int,
    lines: list[int],
    *,
    created_at: str,
    starts_at: str,
    status: str,
    quoted_cents: int,
    deposit_cents: int = 0,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            customer_id,
            starts_at,
            "2026-04-01T09:00:00Z",
            status,
            quoted_cents,
            deposit_cents,
            created_at,
        ),
    )
    reservation_id = int(cursor.lastrowid or 0)
    for asset_id in lines:
        store.connection.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )
    return reservation_id


def _audit(store: Store, action: str, reservation_id: int, detail: str, at: str) -> None:
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', ?, 'reservation', ?, ?, ?)",
        (action, reservation_id, detail, at),
    )


def _rental(
    store: Store,
    reservation_id: int,
    *,
    checked_out_at: str,
    returned_at: str | None,
    deposit_held_cents: int,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            reservation_id,
            checked_out_at,
            "2026-04-01T09:00:00Z",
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
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    note: str = "",
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, "
        "created_at) VALUES (?, ?, ?, ?, ?, '2026-02-20T09:00:00Z')",
        (customer_id, rental_id, kind, amount_cents, note),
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
    insert_customer(store, "CUST-4")

    # 1: still draft.
    _reservation(
        store,
        cust1,
        [gen],
        created_at="2026-02-01T09:00:00Z",
        starts_at="2026-02-03T09:00:00Z",
        status="draft",
        quoted_cents=20000,
        deposit_cents=50000,
    )
    # 2: confirmed, then cancelled.
    cancelled = _reservation(
        store,
        cust1,
        [gen, drill],
        created_at="2026-02-01T09:00:00Z",
        starts_at="2026-02-10T09:00:00Z",
        status="cancelled",
        quoted_cents=30000,
        deposit_cents=80000,
    )
    _audit(store, "reservation.confirmed", cancelled, "customer CUST-1", "2026-02-01T10:00:00Z")
    _audit(store, "reservation.cancelled", cancelled, "was confirmed", "2026-02-09T21:00:00Z")
    # 3: draft cancelled.
    draft_cancel = _reservation(
        store,
        cust1,
        [saw],
        created_at="2026-02-02T09:00:00Z",
        starts_at="2026-02-03T09:00:00Z",
        status="cancelled",
        quoted_cents=5000,
        deposit_cents=10000,
    )
    _audit(store, "reservation.cancelled", draft_cancel, "was draft", "2026-02-02T21:00:00Z")
    # 4: confirmed instantly, then expired.
    expired = _reservation(
        store,
        cust2,
        [saw],
        created_at="2026-02-05T09:00:00Z",
        starts_at="2026-02-07T09:00:00Z",
        status="expired",
        quoted_cents=15000,
        deposit_cents=20000,
    )
    _audit(store, "reservation.confirmed", expired, "customer CUST-2", "2026-02-05T09:00:00Z")
    _audit(
        store,
        "reservation.expired",
        expired,
        "was confirmed, window ended by 2026-02-09T09:00:00Z",
        "2026-02-09T09:00:00Z",
    )
    # 5: checked out an hour late, still out, partly settled.
    out = _reservation(
        store,
        cust2,
        [gen],
        created_at="2026-02-06T09:00:00Z",
        starts_at="2026-02-13T09:00:00Z",
        status="fulfilled",
        quoted_cents=10000,
        deposit_cents=50000,
    )
    _audit(store, "reservation.confirmed", out, "customer CUST-2", "2026-02-06T15:00:00Z")
    out_rental = _rental(
        store,
        out,
        checked_out_at="2026-02-13T10:00:00Z",
        returned_at=None,
        deposit_held_cents=50000,
    )
    _charge(store, out_rental, "rental", 10000)
    _payment(store, cust2, out_rental, "payment", 4000)
    # 6: no lines, no confirmation audit, returned; credit nets billed.
    returned = _reservation(
        store,
        cust2,
        [],
        created_at="2026-02-07T09:00:00Z",
        starts_at="2026-02-14T09:00:00Z",
        status="fulfilled",
        quoted_cents=7000,
        deposit_cents=20000,
    )
    returned_rental = _rental(
        store,
        returned,
        checked_out_at="2026-02-14T08:00:00Z",
        returned_at="2026-02-16T08:00:00Z",
        deposit_held_cents=20000,
    )
    _charge(store, returned_rental, "rental", 7000)
    _charge(store, returned_rental, "other", -1000)
    _payment(store, cust2, returned_rental, "payment", 6000)
    _payment(store, cust2, returned_rental, "refund", 500)
    _payment(store, cust2, returned_rental, "refund", 20000, "deposit refund rental")
    # 7: confirmed, awaiting checkout.
    pending = _reservation(
        store,
        cust3,
        [drill],
        created_at="2026-02-08T09:00:00Z",
        starts_at="2026-02-20T09:00:00Z",
        status="confirmed",
        quoted_cents=3000,
        deposit_cents=10000,
    )
    _audit(store, "reservation.confirmed", pending, "customer CUST-3", "2026-02-09T09:00:00Z")
    # 8: draft expired.
    draft_expired = _reservation(
        store,
        cust3,
        [saw],
        created_at="2026-02-09T09:00:00Z",
        starts_at="2026-02-10T09:00:00Z",
        status="expired",
        quoted_cents=4000,
        deposit_cents=10000,
    )
    _audit(
        store,
        "reservation.expired",
        draft_expired,
        "was draft, window ended by 2026-02-12T09:00:00Z",
        "2026-02-12T09:00:00Z",
    )
    # 9: returned and fully settled after an ordinary refund.
    done = _reservation(
        store,
        cust1,
        [gen],
        created_at="2026-02-10T09:00:00Z",
        starts_at="2026-02-12T09:00:00Z",
        status="fulfilled",
        quoted_cents=20000,
        deposit_cents=50000,
    )
    _audit(store, "reservation.confirmed", done, "customer CUST-1", "2026-02-10T21:00:00Z")
    done_rental = _rental(
        store,
        done,
        checked_out_at="2026-02-12T09:00:00Z",
        returned_at="2026-02-14T09:00:00Z",
        deposit_held_cents=50000,
    )
    _charge(store, done_rental, "rental", 20000)
    _charge(store, done_rental, "late", 2000)
    _payment(store, cust1, done_rental, "payment", 23000)
    _payment(store, cust1, done_rental, "refund", 1000)
    _payment(store, cust1, done_rental, "refund", 50000, "Deposit Refund rental")
    # An unlinked payment settles no single booking in this report.
    _payment(store, cust1, None, "payment", 999999)
    # 10: cancelled from confirmed, confirmation audit missing.
    lost = _reservation(
        store,
        cust2,
        [drill],
        created_at="2026-02-11T09:00:00Z",
        starts_at="2026-02-18T09:00:00Z",
        status="cancelled",
        quoted_cents=6000,
        deposit_cents=10000,
    )
    _audit(store, "reservation.cancelled", lost, "was confirmed", "2026-02-12T09:00:00Z")
    # Created before the window and exactly at its end: both excluded.
    _reservation(
        store,
        cust1,
        [gen],
        created_at="2026-01-31T09:00:00Z",
        starts_at="2026-02-05T09:00:00Z",
        status="fulfilled",
        quoted_cents=999999,
    )
    _reservation(
        store,
        cust1,
        [gen],
        created_at="2026-03-01T00:00:00Z",
        starts_at="2026-03-02T09:00:00Z",
        status="confirmed",
        quoted_cents=888888,
    )


def test_stages_outcomes_and_value_are_exact(store: Store) -> None:
    _seed(store)
    report = funnel_report(store, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["filters"] == {
        "customer_code": None,
        "depot_code": None,
        "category_code": None,
    }
    stages = {row["stage"]: row for row in report["stages"]}
    assert [row["stage"] for row in report["stages"]] == [
        "created",
        "confirmed",
        "checked_out",
        "returned",
    ]
    assert stages["created"]["count"] == 10
    assert stages["created"]["conversion_from_previous_percent"] is None
    assert stages["created"]["conversion_from_created_percent"] == 100.0
    assert stages["created"]["quoted_cents"] == 120000
    assert stages["confirmed"]["count"] == 7
    assert stages["confirmed"]["conversion_from_previous_percent"] == 70.0
    assert stages["confirmed"]["drop_off_count"] == 3
    assert stages["confirmed"]["drop_off_percent"] == 30.0
    assert stages["confirmed"]["quoted_cents"] == 91000
    assert stages["confirmed"]["quoted_share_of_created_percent"] == 75.83
    assert stages["checked_out"]["count"] == 3
    assert stages["checked_out"]["conversion_from_previous_percent"] == 42.86
    assert stages["checked_out"]["conversion_from_created_percent"] == 30.0
    assert stages["checked_out"]["drop_off_count"] == 4
    assert stages["checked_out"]["drop_off_percent"] == 57.14
    assert stages["checked_out"]["quoted_cents"] == 37000
    assert stages["checked_out"]["quoted_share_of_created_percent"] == 30.83
    assert stages["returned"]["count"] == 2
    assert stages["returned"]["conversion_from_previous_percent"] == 66.67
    assert stages["returned"]["conversion_from_created_percent"] == 20.0
    assert stages["returned"]["drop_off_count"] == 1
    assert stages["returned"]["quoted_cents"] == 27000
    assert stages["returned"]["quoted_share_of_created_percent"] == 22.5

    outcomes = report["outcomes"]
    assert outcomes["returned"] == {"count": 2, "share_percent": 20.0, "quoted_cents": 27000}
    assert outcomes["out"]["count"] == 1
    assert outcomes["cancelled"] == {"count": 3, "share_percent": 30.0, "quoted_cents": 41000}
    assert outcomes["expired"]["count"] == 2
    assert outcomes["expired"]["quoted_cents"] == 19000
    assert outcomes["confirmed_pending"]["count"] == 1
    assert outcomes["draft_pending"]["count"] == 1
    assert sum(row["count"] for row in outcomes.values()) == 10
    assert sum(row["quoted_cents"] for row in outcomes.values()) == 120000

    totals = report["totals"]
    assert totals["created_count"] == 10
    assert totals["confirmed_count"] == 7
    assert totals["checked_out_count"] == 3
    assert totals["returned_count"] == 2
    assert totals["confirmation_rate_percent"] == 70.0
    assert totals["checkout_rate_percent"] == 42.86
    assert totals["return_rate_percent"] == 66.67
    assert totals["overall_conversion_percent"] == 20.0
    assert totals["quoted_cents"] == 120000
    assert totals["returned_quoted_cents"] == 27000
    assert totals["asset_line_count"] == 10
    assert totals["unattributed_count"] == 1
    assert totals["billed_cents"] == 38000
    assert totals["settled_cents"] == 31500
    assert totals["outstanding_linked_cents"] == 6500
    assert totals["deposit_held_cents"] == 120000
    assert totals["deposit_refunded_cents"] == 70000
    assert totals["cancelled_from_draft_count"] == 1
    assert totals["cancelled_from_confirmed_count"] == 2
    assert totals["expired_from_draft_count"] == 1
    assert totals["expired_from_confirmed_count"] == 1
    assert totals["missing_confirmation_audit_count"] == 2
    assert totals["status_rental_mismatch_count"] == 0
    assert totals["rental_status_mismatch_count"] == 0


def test_timing_is_exact(store: Store) -> None:
    _seed(store)
    timing = funnel_report(store, START, END)["timing"]
    confirm = timing["seconds_to_confirm"]
    assert confirm["count"] == 5
    assert confirm["total_seconds"] == 154800
    assert confirm["min_seconds"] == 0
    assert confirm["max_seconds"] == 86400
    assert confirm["mean_seconds"] == 30960.0
    assert confirm["median_seconds"] == 21600.0
    assert confirm["p90_seconds"] == 86400
    confirm_checkout = timing["seconds_confirm_to_checkout"]
    assert confirm_checkout["count"] == 2
    assert confirm_checkout["total_seconds"] == 716400
    assert confirm_checkout["mean_seconds"] == 358200.0
    assert confirm_checkout["median_seconds"] == 358200.0
    assert confirm_checkout["p90_seconds"] == 586800
    checkout = timing["seconds_to_checkout"]
    assert checkout["count"] == 3
    assert checkout["total_seconds"] == 1382400
    assert checkout["mean_seconds"] == 460800.0
    assert checkout["median_seconds"] == 601200.0
    offset = timing["checkout_offset_seconds"]
    assert offset["total_seconds"] == 0
    assert offset["mean_seconds"] == 0.0
    assert offset["median_seconds"] == 0.0
    assert offset["min_seconds"] == -3600
    assert offset["max_seconds"] == 3600
    hire = timing["hire_seconds"]
    assert hire["count"] == 2
    assert hire["total_seconds"] == 345600
    assert hire["mean_seconds"] == 172800.0


def test_groupings_bookings_limit_and_rows(store: Store) -> None:
    _seed(store)
    report = funnel_report(store, START, END)
    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["created_count"] == 6
    assert depots["NORTH"]["confirmed_count"] == 5
    assert depots["NORTH"]["checked_out_count"] == 2
    assert depots["NORTH"]["returned_count"] == 1
    assert depots["NORTH"]["overall_conversion_percent"] == 16.67
    assert depots["NORTH"]["quoted_cents"] == 89000
    assert depots["SOUTH"]["created_count"] == 3
    assert depots["SOUTH"]["confirmed_count"] == 1
    assert depots["SOUTH"]["checked_out_count"] == 0
    assert depots["SOUTH"]["checkout_rate_percent"] == 0.0
    assert depots["SOUTH"]["return_rate_percent"] is None
    assert depots["unattributed"]["returned_count"] == 1
    assert sum(row["created_count"] for row in depots.values()) == 10

    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["created_count"] == 3
    assert categories["POWER"]["confirmed_count"] == 2
    assert categories["POWER"]["returned_count"] == 1
    assert categories["POWER"]["quoted_cents"] == 50000
    # The two-asset booking attributes to DRILL-1, first by depot then asset.
    assert categories["LIFT"]["created_count"] == 6
    assert categories["LIFT"]["confirmed_count"] == 4
    assert categories["LIFT"]["checked_out_count"] == 0
    assert categories["LIFT"]["quoted_cents"] == 63000

    customers = report["by_customer"]
    assert [row["customer_code"] for row in customers] == ["CUST-1", "CUST-2", "CUST-3"]
    assert customers[0]["created_count"] == 4
    assert customers[0]["confirmed_count"] == 2
    assert customers[0]["returned_count"] == 1
    assert customers[0]["quoted_cents"] == 75000
    assert customers[1]["confirmed_count"] == 4
    assert customers[1]["confirmation_rate_percent"] == 100.0
    assert customers[1]["checked_out_count"] == 2
    assert customers[2]["blocked"] is True
    assert report["by_created_month"] == [
        {
            "month": "2026-02",
            "created_count": 10,
            "confirmed_count": 7,
            "checked_out_count": 3,
            "returned_count": 2,
            "confirmation_rate_percent": 70.0,
            "checkout_rate_percent": 42.86,
            "return_rate_percent": 66.67,
            "overall_conversion_percent": 20.0,
            "quoted_cents": 120000,
            "returned_quoted_cents": 27000,
        }
    ]

    bookings = report["bookings"]
    assert [row["outcome"] for row in bookings] == [
        "draft_pending",
        "cancelled",
        "cancelled",
        "expired",
        "out",
        "returned",
        "confirmed_pending",
        "expired",
        "returned",
        "cancelled",
    ]
    assert bookings[1]["furthest_stage"] == "confirmed"
    assert bookings[1]["exit_from"] == "confirmed"
    assert bookings[1]["asset_codes"] == ["DRILL-1", "GEN-1"]
    assert bookings[5]["furthest_stage"] == "returned"
    assert bookings[5]["confirmed_at"] is None
    assert bookings[5]["billed_cents"] == 6000
    assert bookings[5]["settled_cents"] == 5500
    assert bookings[9]["exit_from"] == "confirmed"

    limited = funnel_report(store, START, END, limit=3)
    assert limited["booking_count"] == 3
    assert limited["truncated"] is True
    assert limited["totals"]["created_count"] == 10

    rows = funnel_rows(report)
    assert [row["stage"] for row in rows] == ["created", "confirmed", "checked_out", "returned"]
    assert rows[2]["conversion_from_previous_percent"] == 42.86
    assert rows[3]["quoted_cents"] == 27000
    with raises_code(ValidationError, "bad_report"):
        funnel_rows({"stages": [{"nope": 1}]})
    with raises_code(ValidationError, "bad_report"):
        funnel_rows({})


def test_filters_single_customer_and_offset(store: Store) -> None:
    _seed(store)
    north = funnel_report(store, START, END, depot_code="NORTH")
    assert north["totals"]["created_count"] == 6
    assert north["totals"]["returned_count"] == 1
    lift = funnel_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["created_count"] == 6
    assert lift["totals"]["checked_out_count"] == 0

    single = customer_funnel(store, "CUST-2", START, END)
    assert single["customer_code"] == "CUST-2"
    assert single["created_count"] == 4
    assert single["overall_conversion_percent"] == 25.0
    quiet = customer_funnel(store, "CUST-4", START, END)
    assert quiet["created_count"] == 0
    assert quiet["confirmation_rate_percent"] is None
    assert quiet["overall_conversion_percent"] is None

    offset = funnel_report(store, "2026-02-01T01:00:00+01:00", "2026-03-01T01:00:00+01:00")
    assert offset["totals"] == funnel_report(store, START, END)["totals"]
    assert offset["stages"] == funnel_report(store, START, END)["stages"]


def test_inconsistent_rows_are_counted_not_repaired(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", north, power)
    cust = insert_customer(store, "CUST-1")
    # Cancelled on paper, but a returned rental exists: rental wins.
    odd = _reservation(
        store,
        cust,
        [gen],
        created_at="2026-02-03T09:00:00Z",
        starts_at="2026-02-04T09:00:00Z",
        status="cancelled",
        quoted_cents=10000,
    )
    rental = _rental(
        store,
        odd,
        checked_out_at="2026-02-04T09:00:00Z",
        returned_at="2026-02-05T09:00:00Z",
        deposit_held_cents=0,
    )
    store.connection.execute("UPDATE rentals SET status = 'out' WHERE id = ?", (rental,))
    # Fulfilled on paper with no rental: never checked out.
    _reservation(
        store,
        cust,
        [gen],
        created_at="2026-02-04T09:00:00Z",
        starts_at="2026-02-05T09:00:00Z",
        status="fulfilled",
        quoted_cents=5000,
    )
    report = funnel_report(store, START, END)
    assert report["totals"]["created_count"] == 2
    assert report["totals"]["confirmed_count"] == 2
    assert report["totals"]["checked_out_count"] == 1
    assert report["totals"]["returned_count"] == 1
    assert report["outcomes"]["returned"]["count"] == 1
    assert report["outcomes"]["confirmed_pending"]["count"] == 1
    assert report["outcomes"]["cancelled"]["count"] == 0
    assert report["totals"]["status_rental_mismatch_count"] == 1
    assert report["totals"]["rental_status_mismatch_count"] == 1
    assert report["totals"]["missing_confirmation_audit_count"] == 2


def test_empty_read_only_and_validation(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    funnel_report(store, START, END)
    assert audit_count(store) == before

    empty = funnel_report(store, "2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z")
    assert empty["totals"]["created_count"] == 0
    assert empty["totals"]["overall_conversion_percent"] is None
    assert empty["stages"][0]["count"] == 0
    assert empty["stages"][1]["conversion_from_previous_percent"] is None
    assert empty["outcomes"]["returned"]["share_percent"] is None
    assert empty["timing"]["seconds_to_confirm"]["count"] == 0
    assert empty["timing"]["seconds_to_confirm"]["mean_seconds"] is None
    assert empty["bookings"] == []
    assert empty["truncated"] is False

    with raises_code(ValidationError, "bad_window"):
        funnel_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        funnel_report(store, START, START)
    with raises_code(ValidationError, "bad_time"):
        funnel_report(store, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        funnel_report(store, "2026-02-01T00:00:00", END)
    with raises_code(ValidationError, "bad_int"):
        funnel_report(store, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        funnel_report(store, START, END, limit=True)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        funnel_report(store, START, END, limit=10**5000)
    with raises_code(NotFoundError, "customer_not_found"):
        funnel_report(store, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        funnel_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        funnel_report(store, START, END, category_code="NOPE")
    with raises_code(NotFoundError, "customer_not_found"):
        customer_funnel(store, "NOPE", START, END)


@pytest.mark.parametrize("limit", [1, 10, 1000])
def test_limit_boundaries(store: Store, limit: int) -> None:
    _seed(store)
    report = funnel_report(store, START, END, limit=limit)
    assert report["booking_count"] == min(limit, 10)
    assert report["truncated"] is (limit < 10)
