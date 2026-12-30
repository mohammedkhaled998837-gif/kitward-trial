"""Payment reminders: who is due a chase, at what escalation level.

The schedule is derived, never stored: a customer's position comes from
:func:`kitward.ledger_reports.receivables_aging` (positive balance
allocated to rentals oldest-due-first, deposit custody excluded), and
the age of the oldest allocated debt fixes the escalation level the
customer has reached:

- level 1 ``gentle`` from 1 whole day overdue,
- level 2 ``firm`` from 14 days,
- level 3 ``final`` from 30 days,
- level 4 ``collections`` from 60 days.

A reminder is due when the customer owes money that is at least one
day overdue and any of these holds: no readable reminder has ever been
sent (``first_reminder``), the level implied by the current age is
higher than the level last sent (``escalation``, due immediately, not
held back by the repeat interval), or ``repeat_days`` have elapsed
since the last reminder was sent (``repeat``). The level to send is
always the level implied now, so a part-payment that clears the
oldest debt lowers the next reminder instead of repeating a threat
the figures no longer support. When nothing is due, ``next_due_at``
names the earlier of the repeat instant and the instant the next
escalation threshold is crossed.

Sent reminders are audit markers on the customer
(``payment_reminder.sent``, JSON detail, no schema change) snapshotting
the balance, overdue amount, aging buckets, oldest due date and age
that justified the level, so the trail explains itself without the
schedule being re-run. Recording a send the schedule does not call
for is refused: there is no quiet way to chase a customer early or
twice. Unreadable markers (direct database writes only) are counted
and excluded; a corrupt record never suppresses a due reminder.
"""

from __future__ import annotations

from typing import Any

from kitward import markers
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.payment_reminders_markers import (
    CHANNELS,
    ESCALATION_LEVELS,
    SENT_ACTION,
)
from kitward.payment_reminders_markers import (
    reminders as _reminders,
)
from kitward.payment_reminders_schedule import (
    AGING_KEYS as _AGING_KEYS,
)
from kitward.payment_reminders_schedule import (
    checked_repeat_days as _checked_repeat_days,
)
from kitward.payment_reminders_schedule import reminder_schedule
from kitward.reports import Instant
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import (
    checked_optional_text,
    require_actor,
    require_choice,
    require_code,
    require_int,
)

__all__ = [
    "CHANNELS",
    "ESCALATION_LEVELS",
    "SENT_ACTION",
    "list_reminders",
    "record_reminder_sent",
    "reminder_schedule",
    "reminder_summary",
]


def record_reminder_sent(
    store: Store,
    actor: str,
    customer_code: str,
    *,
    at: Instant | None = None,
    channel: str = "email",
    note: str = "",
    repeat_days: int = 14,
) -> dict[str, Any]:
    """Record that the due reminder was sent, at the implied level.

    The schedule is recomputed inside the write transaction at ``at``,
    so the level and figures snapshotted are the ones acted on. A
    customer with nothing overdue refuses ``nothing_overdue`` and one
    whose next reminder is not yet due refuses ``reminder_not_due``;
    both write nothing. ``at`` may be backdated to when the reminder
    actually went out, but not before the previous reminder.
    """
    actor = require_actor(actor)
    code = require_code(customer_code, field="customer_code")
    channel = require_choice(channel, CHANNELS, field="channel")
    note = checked_optional_text(note, field="note")
    repeat = _checked_repeat_days(repeat_days)
    moment = markers.stored_moment(at, field="at")
    with store.transaction():
        customer = store.fetch_one("SELECT id FROM customers WHERE code = ?", (code,))
        if customer is None:
            raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
        schedule = reminder_schedule(store, moment, repeat_days=repeat)
        row = next(
            (entry for entry in schedule["customers"] if entry["customer_code"] == code), None
        )
        if row is None or int(row["implied_level"]) == 0:
            raise StateError(
                f"customer {code!r} has nothing overdue to chase", code="nothing_overdue"
            )
        last = row["last_reminder"]
        if last is not None and moment < markers.stored_moment(
            str(last["sent_at"]), field="sent_at"
        ):
            raise ValidationError(
                f"at is before the last reminder sent at {last['sent_at']}", code="bad_time"
            )
        if not row["due"]:
            raise StateError(
                f"next reminder for {code!r} is not due until {row['next_due_at']}",
                code="reminder_not_due",
            )
        markers.write_marker(
            store,
            actor,
            SENT_ACTION,
            "customer",
            int(customer["id"]),
            {
                "level": row["level"],
                "level_name": row["level_name"],
                "channel": channel,
                "sent_at": format_instant(moment),
                "balance_cents": row["balance_cents"],
                "overdue_cents": row["overdue_cents"],
                "oldest_due_at": row["oldest_due_at"],
                "oldest_age_days": row["oldest_age_days"],
                "due_reason": row["due_reason"],
                **{key: row[key] for key in _AGING_KEYS},
                "note": note,
            },
        )
        reminders, _unreadable = _reminders(store)
        sent: dict[str, Any] = next(
            reminder for reminder in reversed(reminders) if reminder["customer_code"] == code
        )
        return sent


def list_reminders(
    store: Store,
    customer_code: str | None = None,
    *,
    level: int | None = None,
) -> dict[str, Any]:
    """Sent reminders oldest first; unknown customers are refused."""
    if level is not None:
        level = require_int(level, field="level", minimum=1, maximum=ESCALATION_LEVELS[-1][0])
    code: str | None = None
    if customer_code is not None:
        code = require_code(customer_code, field="customer_code")
        if store.fetch_one("SELECT id FROM customers WHERE code = ?", (code,)) is None:
            raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
    reminders, unreadable = _reminders(store)
    if code is not None:
        reminders = [item for item in reminders if item["customer_code"] == code]
    if level is not None:
        reminders = [item for item in reminders if item["level"] == level]
    return {"reminders": reminders, "count": len(reminders), "unreadable_records": unreadable}


def reminder_summary(
    store: Store,
    *,
    starts_at: Instant | None = None,
    ends_at: Instant | None = None,
) -> dict[str, Any]:
    """Sent-reminder counts by level and channel over a half-open window."""
    start = markers.stored_moment(starts_at, field="starts_at") if starts_at is not None else None
    end = markers.stored_moment(ends_at, field="ends_at") if ends_at is not None else None
    if start is not None and end is not None and end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    reminders, unreadable = _reminders(store)
    windowed = [
        item
        for item in reminders
        if (start is None or str(item["sent_at"]) >= format_instant(start))
        and (end is None or str(item["sent_at"]) < format_instant(end))
    ]
    return {
        "starts_at": format_instant(start) if start is not None else None,
        "ends_at": format_instant(end) if end is not None else None,
        "count": len(windowed),
        "customer_count": len({str(item["customer_code"]) for item in windowed}),
        "by_level": {
            name: sum(1 for item in windowed if item["level"] == level)
            for level, name, _days in ESCALATION_LEVELS
        },
        "by_channel": {
            channel: sum(1 for item in windowed if item["channel"] == channel)
            for channel in CHANNELS
        },
        "balance_cents": sum(int(item["balance_cents"]) for item in windowed),
        "overdue_cents": sum(int(item["overdue_cents"]) for item in windowed),
        "unreadable_records": unreadable,
    }
