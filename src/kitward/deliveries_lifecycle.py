"""Job lifecycle transitions for delivery and collection jobs.

Dispatching and completing re-check that the rental is still out: once
the equipment is back there is nothing to deliver or collect, so the
job is failed (reversing its fee) instead of completed. Failing or
cancelling stays allowed after a return, so the fee can always be
reversed; only running the trip is refused.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.deliveries_checks import ACTIVE_STATUSES as _ACTIVE_STATUSES
from kitward.deliveries_checks import checked_id as _checked_id
from kitward.deliveries_checks import checked_optional_text as _checked_optional_text
from kitward.deliveries_checks import delivery_row as _delivery_row
from kitward.deliveries_checks import require_aware as _require_aware
from kitward.errors import StateError, ValidationError
from kitward.ledger import insert_charge, rental_row
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import require_actor


def require_rental_out(store: Store, delivery: dict[str, Any], verb: str) -> None:
    """Refuse to run a job whose rental is no longer out.

    Runs inside the dispatch/complete transaction. Failing or
    cancelling stays allowed after a return, so the fee can always be
    reversed; only running the trip is refused.
    """
    rental = rental_row(store, int(delivery["rental_id"]))
    if rental["status"] != "out":
        raise StateError(
            f"rental {delivery['rental_id']} is {rental['status']}, not out; "
            f"a {delivery['kind']} cannot be {verb} once the equipment is back",
            code="rental_not_out",
        )


def dispatch_delivery(store: Store, actor: str, delivery_id: int) -> dict[str, Any]:
    """Send a scheduled job on the road: ``scheduled`` to ``en_route``."""
    actor = require_actor(actor)
    delivery_id = _checked_id(delivery_id, field="delivery_id")
    with store.transaction():
        delivery = _delivery_row(store, delivery_id)
        if delivery["status"] != "scheduled":
            raise StateError(
                f"delivery {delivery_id} is {delivery['status']}, not scheduled; "
                "only a scheduled job can be dispatched",
                code="bad_transition",
            )
        require_rental_out(store, delivery, "dispatched")
        store.connection.execute(
            "UPDATE deliveries SET status = 'en_route' WHERE id = ?", (delivery_id,)
        )
        store.audit(
            actor,
            "delivery.dispatch",
            "delivery",
            delivery_id,
            f"rental {delivery['rental_id']} {delivery['kind']} to {delivery['address']}",
        )
        return _delivery_row(store, delivery_id)


def complete_delivery(
    store: Store,
    actor: str,
    delivery_id: int,
    completed_at: datetime | None = None,
) -> dict[str, Any]:
    """Mark an en-route job done, stamping when it completed.

    ``completed_at`` defaults to now; pass it when recording a trip after
    the fact. Completing a collection does not return the rental.
    """
    actor = require_actor(actor)
    delivery_id = _checked_id(delivery_id, field="delivery_id")
    completed = (
        _require_aware(completed_at, field="completed_at")
        if completed_at is not None
        else utc_now()
    )
    with store.transaction():
        delivery = _delivery_row(store, delivery_id)
        if delivery["status"] != "en_route":
            raise StateError(
                f"delivery {delivery_id} is {delivery['status']}, not en_route; "
                "dispatch it before completing it",
                code="bad_transition",
            )
        require_rental_out(store, delivery, "completed")
        if format_instant(completed) < str(delivery["scheduled_at"]):
            raise ValidationError(
                f"completed_at {format_instant(completed)} is before the job was "
                f"scheduled ({delivery['scheduled_at']})",
                code="bad_time",
            )
        store.connection.execute(
            "UPDATE deliveries SET status = 'done', completed_at = ? WHERE id = ?",
            (format_instant(completed), delivery_id),
        )
        store.audit(
            actor,
            "delivery.complete",
            "delivery",
            delivery_id,
            f"rental {delivery['rental_id']} {delivery['kind']} "
            f"completed {format_instant(completed)}",
        )
        return _delivery_row(store, delivery_id)


def reverse_fee(
    store: Store, delivery: dict[str, Any], verb: str, reason: str
) -> dict[str, Any] | None:
    """Undo a scheduled job's fee with a negative adjustment charge.

    Runs at most once per job: only the fail/cancel transitions call it,
    and both land in terminal states that cannot transition again.
    """
    fee_cents = int(delivery["fee_cents"])
    if fee_cents <= 0:
        return None
    note = f"delivery {delivery['id']} {delivery['kind']} fee reversal ({verb})"
    if reason:
        note = f"{note}: {reason}"
    return insert_charge(store, int(delivery["rental_id"]), "delivery", -fee_cents, note)


def close_job(
    store: Store,
    actor: str,
    delivery_id: int,
    *,
    target: str,
    allowed: tuple[str, ...],
    verb: str,
    reason: str,
) -> dict[str, Any]:
    """Shared fail/cancel path: transition, reverse the fee, audit."""
    with store.transaction():
        delivery = _delivery_row(store, delivery_id)
        if delivery["status"] not in allowed:
            hint = (
                "; an en-route job is failed, not cancelled"
                if target == "cancelled" and delivery["status"] == "en_route"
                else ""
            )
            raise StateError(
                f"delivery {delivery_id} is {delivery['status']} and cannot be {verb}{hint}",
                code="bad_transition",
            )
        note = str(delivery["note"])
        if reason:
            note = f"{note} ({verb}: {reason})" if note else f"{verb}: {reason}"
        store.connection.execute(
            "UPDATE deliveries SET status = ?, note = ? WHERE id = ?",
            (target, note, delivery_id),
        )
        reversal = reverse_fee(store, delivery, verb, reason)
        store.audit(
            actor,
            f"delivery.{verb}",
            "delivery",
            delivery_id,
            f"rental {delivery['rental_id']} {delivery['kind']} {verb} "
            f"fee reversed {delivery['fee_cents'] if reversal else 0}"
            + (f" reason {reason}" if reason else ""),
        )
        result = _delivery_row(store, delivery_id)
        result["reversal_charge"] = reversal
        return result


def fail_delivery(store: Store, actor: str, delivery_id: int, reason: str = "") -> dict[str, Any]:
    """Fail a scheduled or en-route job, reversing any fee charged.

    The returned row carries the reversal under ``reversal_charge``
    (``None`` when the trip was free). A fresh job of the same kind may
    then be scheduled as the retry.
    """
    actor = require_actor(actor)
    delivery_id = _checked_id(delivery_id, field="delivery_id")
    reason = _checked_optional_text(reason, field="reason")
    return close_job(
        store,
        actor,
        delivery_id,
        target="failed",
        allowed=_ACTIVE_STATUSES,
        verb="failed",
        reason=reason,
    )


def cancel_delivery(store: Store, actor: str, delivery_id: int, reason: str = "") -> dict[str, Any]:
    """Cancel a job that has not left yet, reversing any fee charged.

    Only a ``scheduled`` job can be cancelled; once it is en route the
    trip is happening, so it is completed or failed instead.
    """
    actor = require_actor(actor)
    delivery_id = _checked_id(delivery_id, field="delivery_id")
    reason = _checked_optional_text(reason, field="reason")
    return close_job(
        store,
        actor,
        delivery_id,
        target="cancelled",
        allowed=("scheduled",),
        verb="cancelled",
        reason=reason,
    )
