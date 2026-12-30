"""Shift handover: one snapshot of everything the next operator owns.

The report answers "what is live right now, and what needs attention
before this shift ends?" in a single read-only pass:

- ``out_rentals`` — every rental still out, oldest due date first.
- ``overdue_rentals`` — the out rentals whose due instant is strictly
  before ``as_of``.
- ``due_today`` — out rentals due at or after ``as_of`` but before the
  end of ``as_of``'s UTC day. Overdue and due-today are disjoint by
  construction, so the two counts can be added without double counting
  a rental that was due earlier today.
- ``maintenance_in_progress`` — orders in ``in_progress``; scheduled
  work that has not started is not this shift's problem yet.
- ``pending_deliveries`` — deliveries and collections still
  ``scheduled`` or ``en_route``, each flagged when its scheduled
  instant has already passed.
- ``unread_notifications`` — notifications nobody has read.
- ``open_claims`` — claims in ``open``, ``assessed`` or ``approved``;
  settled and rejected claims are history.

Every section carries ``count``, the exact ``ids`` in report order and
the ``items`` behind them, so a handover can be checked line by line
against the underlying records.

``as_of`` classifies due dates; it does not reconstruct history. The
sections describe the database as it stands, so passing yesterday's
instant reclassifies today's rentals against yesterday, it does not
show yesterday's fleet.

:func:`record_handover` runs the same report inside a write
transaction and marks it in the audit trail with the section counts
and ids, so the incoming operator's starting point is on record.
Recording a handover with overdue rentals or unread notifications is
allowed and usually the point: the audit row is evidence of what was
handed over, not a claim that everything was tidy.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from kitward.errors import ValidationError
from kitward.markers import Instant, stored_moment
from kitward.shift_handover_sections import claim_items as _claim_items
from kitward.shift_handover_sections import delivery_items as _delivery_items
from kitward.shift_handover_sections import maintenance_items as _maintenance_items
from kitward.shift_handover_sections import notification_items as _notification_items
from kitward.shift_handover_sections import rental_items as _rental_items
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import checked_optional_text, require_actor

__all__ = ["handover_report", "record_handover"]

UTC = timezone.utc


def _moment(as_of: Instant | None) -> tuple[datetime, str]:
    # stored_moment refuses fractional seconds in either spelling,
    # offset-less or broken tzinfo, and unrepresentable instants,
    # rather than truncating or crashing raw; None means now.
    moment = stored_moment(as_of, field="as_of")
    if moment.date() == date.max:
        # The report carries the end of as_of's UTC day, which has no
        # representable instant on the last day; refuse typed instead
        # of overflowing in the day-end arithmetic.
        raise ValidationError(
            "as_of is beyond the last day with a representable day end",
            code="bad_time",
        )
    return moment, format_instant(moment)


def _section(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "count": len(items),
        "ids": [int(item["id"]) for item in items],
        "items": items,
    }


def handover_report(store: Store, as_of: Instant | None = None) -> dict[str, Any]:
    """The live snapshot one operator hands to the next. Read-only."""
    moment, as_of_text = _moment(as_of)
    day_end = datetime.combine(moment.date() + timedelta(days=1), time.min, tzinfo=UTC)
    day_end_text = format_instant(day_end)

    rentals = _rental_items(store)
    overdue = [item for item in rentals if item["due_at"] < as_of_text]
    due_today = [item for item in rentals if as_of_text <= item["due_at"] < day_end_text]
    maintenance = _maintenance_items(store)
    deliveries = _delivery_items(store, as_of_text)
    notifications = _notification_items(store)
    claims = _claim_items(store)

    sections = {
        "out_rentals": _section(rentals),
        "overdue_rentals": _section(overdue),
        "due_today": _section(due_today),
        "maintenance_in_progress": _section(maintenance),
        "pending_deliveries": _section(deliveries),
        "unread_notifications": _section(notifications),
        "open_claims": _section(claims),
    }
    return {
        "as_of": as_of_text,
        "day_ends_at": day_end_text,
        **sections,
        "summary": {
            "out_rentals": len(rentals),
            "overdue_rentals": len(overdue),
            "due_today": len(due_today),
            "maintenance_in_progress": len(maintenance),
            "pending_deliveries": len(deliveries),
            "overdue_deliveries": sum(1 for item in deliveries if item["overdue"]),
            "unread_notifications": len(notifications),
            "open_claims": len(claims),
            "deposits_held_cents": sum(item["deposit_held_cents"] for item in rentals),
            "open_claims_claimed_cents": sum(item["claimed_cents"] for item in claims),
            "open_claims_assessed_cents": sum(item["assessed_cents"] or 0 for item in claims),
        },
    }


def record_handover(
    store: Store,
    actor: str,
    as_of: Instant | None = None,
    *,
    note: str = "",
) -> dict[str, Any]:
    """Take the snapshot and mark the handover in the audit trail.

    The audit detail carries every section count with its ids, so the
    record stands on its own after the live state has moved on. The
    returned report is the snapshot plus ``recorded`` and the audit
    row's ``audit_id``. A blank actor or a malformed ``as_of`` is
    refused before anything is written.
    """
    actor = require_actor(actor)
    note = checked_optional_text(note, field="note")
    # Validate as_of before opening the transaction so a refusal
    # cannot leave a partial audit row behind.
    _moment(as_of)
    with store.transaction():
        report = handover_report(store, as_of)
        summary = report["summary"]
        detail = (
            f"as_of {report['as_of']}, "
            f"out {summary['out_rentals']} ({_ids(report['out_rentals'])}), "
            f"overdue {summary['overdue_rentals']} ({_ids(report['overdue_rentals'])}), "
            f"due_today {summary['due_today']} ({_ids(report['due_today'])}), "
            f"maintenance {summary['maintenance_in_progress']} "
            f"({_ids(report['maintenance_in_progress'])}), "
            f"deliveries {summary['pending_deliveries']} "
            f"({_ids(report['pending_deliveries'])}), "
            f"unread {summary['unread_notifications']} "
            f"({_ids(report['unread_notifications'])}), "
            f"claims {summary['open_claims']} ({_ids(report['open_claims'])})"
        )
        if note:
            detail = f"{detail}; note: {note}"
        store.audit(actor, "shift_handover.record", "shift_handover", None, detail)
        row = store.fetch_one("SELECT MAX(id) AS id FROM audit_log")
        assert row is not None
        audit_id = int(row["id"])
    return {**report, "recorded": True, "audit_id": audit_id, "actor": actor, "note": note}


def _ids(section: dict[str, Any]) -> str:
    return ", ".join(str(item_id) for item_id in section["ids"]) or "none"
