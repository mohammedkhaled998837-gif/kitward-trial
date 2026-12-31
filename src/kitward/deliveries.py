"""Delivery and collection logistics for rentals that are out.

A delivery takes rented equipment to the customer; a collection brings it
back. Both are scheduled against a rental, because a rental is the record
that equipment left the depot: there is nothing to deliver or collect
before checkout, and once a rental is returned the equipment is already
back, so scheduling either kind against a returned rental is refused.
Within that, the timing rules follow the rental's own instants:

- a delivery must be scheduled at or after checkout and no later than
  the rental's due instant -- delivering after the equipment is due back
  is not a delivery, it is a mistake in the diary;
- a collection must be scheduled at or after checkout, with no upper
  bound -- collecting late, after the due instant, is exactly when a
  collection run matters most.

Dispatching and completing re-check that the rental is still out: once
the equipment is back there is nothing to deliver or collect, so the
job is failed (reversing its fee) instead of completed.

Only one active (``scheduled`` or ``en_route``) job of each kind may exist
per rental at a time; a second one is a duplicate, not a second trip.
Once a job reaches a terminal state (``done``, ``failed``, ``cancelled``)
a fresh job of the same kind may be scheduled, which is how a failed
delivery is retried.

A positive fee is charged to the rental at scheduling time as a
``delivery`` charge (the ledger's charge kind for both directions; the
charge note says which). If the job then fails or is cancelled, the fee
is reversed with a negative ``delivery`` adjustment charge, so the
customer never pays for a trip that did not happen. Completing a
collection does not return the rental: return stays with
:mod:`kitward.rentals`, where late, damage and cleaning charges and the
meter reading are settled.
"""

from __future__ import annotations

from datetime import date as calendar_date
from datetime import datetime
from typing import Any

from kitward.deliveries_checks import DELIVERY_KINDS, DELIVERY_STATUSES
from kitward.deliveries_checks import checked_choice as _checked_choice
from kitward.deliveries_checks import checked_fee as _checked_fee
from kitward.deliveries_checks import checked_id as _checked_id
from kitward.deliveries_checks import checked_optional_text as _checked_optional_text
from kitward.deliveries_checks import day_window as _day_window
from kitward.deliveries_checks import delivery_row as _delivery_row
from kitward.deliveries_checks import require_aware as _require_aware
from kitward.deliveries_lifecycle import (
    cancel_delivery,
    complete_delivery,
    dispatch_delivery,
    fail_delivery,
)
from kitward.errors import ConflictError, StateError, ValidationError
from kitward.ledger import insert_charge, rental_row
from kitward.store import Store, money_event_at_or_today, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.timeparse import require_day as _require_day
from kitward.validation import require_actor, require_text

__all__ = [
    "DELIVERY_KINDS",
    "DELIVERY_STATUSES",
    "cancel_delivery",
    "complete_delivery",
    "delivery_manifest",
    "dispatch_delivery",
    "fail_delivery",
    "list_deliveries",
    "schedule_delivery",
]


def schedule_delivery(
    store: Store,
    actor: str,
    rental_id: int,
    kind: str,
    address: str,
    scheduled_at: datetime,
    fee_cents: int = 0,
    note: str = "",
) -> dict[str, Any]:
    """Schedule a delivery or collection against a rental that is out.

    See the module docstring for the timing and duplicate rules. A
    positive ``fee_cents`` is charged to the rental immediately: a
    trip already past keeps its trip day, and tomorrow's trip is
    dated today, so scheduling it never records money before it
    happens; the
    returned row carries that charge under ``charge`` (``None`` when the
    trip is free).
    """
    actor = require_actor(actor)
    rental_id = _checked_id(rental_id, field="rental_id")
    kind = _checked_choice(kind, DELIVERY_KINDS, field="kind")
    address = require_text(address, field="address", max_length=300)
    scheduled_at = _require_aware(scheduled_at, field="scheduled_at")
    fee_cents = _checked_fee(fee_cents)
    note = _checked_optional_text(note, field="note")
    with store.transaction():
        rental = rental_row(store, rental_id)
        if rental["status"] != "out":
            raise StateError(
                f"rental {rental_id} is {rental['status']}, not out; "
                f"a {kind} can only be scheduled while the equipment is out",
                code="rental_not_out",
            )
        checked_out_at = parse_instant(str(rental["checked_out_at"]), field="checked_out_at")
        if scheduled_at < checked_out_at:
            raise ValidationError(
                f"{kind} scheduled at {format_instant(scheduled_at)} is before "
                f"checkout {rental['checked_out_at']}",
                code="before_checkout",
            )
        if kind == "delivery":
            due_at = parse_instant(str(rental["due_at"]), field="due_at")
            if scheduled_at > due_at:
                raise ValidationError(
                    f"delivery scheduled at {format_instant(scheduled_at)} is after "
                    f"the rental due instant {rental['due_at']}",
                    code="delivery_after_due",
                )
        duplicate = store.fetch_one(
            "SELECT id, status FROM deliveries WHERE rental_id = ? AND kind = ? "
            "AND status IN ('scheduled', 'en_route') ORDER BY id LIMIT 1",
            (rental_id, kind),
        )
        if duplicate is not None:
            raise ConflictError(
                f"rental {rental_id} already has an active {kind} "
                f"(delivery {duplicate['id']}, {duplicate['status']}); "
                "finish, fail or cancel it before scheduling another",
                code="duplicate_delivery",
            )
        cursor = store.connection.execute(
            "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, "
            "fee_cents, note, created_at, completed_at) "
            "VALUES (?, ?, ?, ?, 'scheduled', ?, ?, ?, NULL)",
            (
                rental_id,
                kind,
                address,
                format_instant(scheduled_at),
                fee_cents,
                note,
                format_instant(utc_now()),
            ),
        )
        delivery_id = int(cursor.lastrowid or 0)
        charge = None
        if fee_cents > 0:
            charge = insert_charge(
                store,
                rental_id,
                "delivery",
                fee_cents,
                f"delivery {delivery_id} {kind} fee",
                event_at=money_event_at_or_today(store, scheduled_at),
            )
        store.audit(
            actor,
            "delivery.schedule",
            "delivery",
            delivery_id,
            f"rental {rental_id} {kind} at {format_instant(scheduled_at)} fee {fee_cents}",
        )
        result = _delivery_row(store, delivery_id)
        result["charge"] = charge
        return result


def list_deliveries(
    store: Store,
    rental_id: int | None = None,
    status: str | None = None,
    on_date: calendar_date | str | None = None,
) -> list[dict[str, Any]]:
    """Jobs in scheduled order, optionally filtered.

    ``on_date`` keeps jobs scheduled on that UTC calendar day. Filtering
    by a rental that does not exist simply matches nothing.
    """
    if rental_id is not None:
        rental_id = _checked_id(rental_id, field="rental_id")
    if status is not None:
        status = _checked_choice(status, DELIVERY_STATUSES, field="status")
    day_start, day_end = (None, None)
    if on_date is not None:
        day_start, day_end = _day_window(_require_day(on_date, field="on_date"))
    return store.fetch_all(
        "SELECT d.*, c.code AS customer_code FROM deliveries d "
        "JOIN rentals rt ON rt.id = d.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id "
        "WHERE (? IS NULL OR d.rental_id = ?) "
        "AND (? IS NULL OR d.status = ?) "
        "AND (? IS NULL OR (d.scheduled_at >= ? AND d.scheduled_at < ?)) "
        "ORDER BY d.scheduled_at, d.id",
        (rental_id, rental_id, status, status, day_start, day_start, day_end),
    )


def delivery_manifest(store: Store, date: calendar_date | str) -> dict[str, Any]:
    """One UTC day's run sheet: the jobs plus counts and fees by status.

    ``by_status`` covers every status, zero-filled, so a quiet day reads
    as zeros rather than missing keys. Fees there are the scheduled fees
    as booked; ``net_fee_cents`` excludes failed and cancelled jobs, whose
    fees were reversed, and is what the day's trips actually earn if the
    remaining jobs run.
    """
    day = _require_day(date, field="date")
    day_start, day_end = _day_window(day)
    grouped = store.fetch_all(
        "SELECT status, COUNT(*) AS jobs, COALESCE(SUM(fee_cents), 0) AS fees "
        "FROM deliveries WHERE scheduled_at >= ? AND scheduled_at < ? GROUP BY status",
        (day_start, day_end),
    )
    by_status = {status: {"count": 0, "fee_cents": 0} for status in DELIVERY_STATUSES}
    for row in grouped:
        by_status[str(row["status"])] = {"count": int(row["jobs"]), "fee_cents": int(row["fees"])}
    return {
        "date": day.isoformat(),
        "deliveries": list_deliveries(store, on_date=day),
        "by_status": by_status,
        "total_count": sum(entry["count"] for entry in by_status.values()),
        "total_fee_cents": sum(entry["fee_cents"] for entry in by_status.values()),
        "net_fee_cents": sum(
            entry["fee_cents"]
            for status, entry in by_status.items()
            if status not in ("failed", "cancelled")
        ),
    }
