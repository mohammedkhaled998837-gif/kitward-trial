"""Derived reminder schedule: who is due a chase, and when next."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward import markers
from kitward.ledger_reports import receivables_aging
from kitward.payment_reminders_markers import ESCALATION_LEVELS
from kitward.payment_reminders_markers import level_for_age as _level_for_age
from kitward.payment_reminders_markers import reminders as _reminders
from kitward.payment_reminders_markers import threshold_days as _threshold_days
from kitward.reports import Instant, _instant_text, customer_balances
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_int

AGING_KEYS = (
    "current_cents",
    "days_1_30_cents",
    "days_31_60_cents",
    "days_61_90_cents",
    "days_over_90_cents",
)
MAX_REPEAT_DAYS = 365


def checked_repeat_days(repeat_days: int) -> int:
    return require_int(repeat_days, field="repeat_days", minimum=1, maximum=MAX_REPEAT_DAYS)


def schedule_row(
    register: dict[str, Any],
    balance: dict[str, Any],
    aged: dict[str, Any] | None,
    sent: list[dict[str, Any]],
    moment: datetime,
    repeat_days: int,
) -> dict[str, Any]:
    buckets = {key: int(aged[key]) if aged is not None else 0 for key in AGING_KEYS}
    overdue_cents = sum(buckets[key] for key in AGING_KEYS[1:])
    oldest_due_at = aged["oldest_due_at"] if aged is not None else None
    raw_age_days: int | None = None
    due_moment: datetime | None = None
    if oldest_due_at is not None:
        due_moment, _ = _instant_text(str(oldest_due_at), field="due_at")
        raw_age_days = int((moment - due_moment).total_seconds()) // 86400
    implied_level, implied_name = _level_for_age(raw_age_days or 0)
    last = sent[-1] if sent else None

    due = False
    due_reason: str | None = None
    due_at: datetime | None = None
    next_due_at: datetime | None = None
    if implied_level > 0 and due_moment is not None:
        level_instant = due_moment + timedelta(days=_threshold_days(implied_level))
        if last is None:
            due, due_reason, due_at = True, "first_reminder", level_instant
        else:
            last_sent = markers.stored_moment(str(last["sent_at"]), field="sent_at")
            repeat_instant = last_sent + timedelta(days=repeat_days)
            if implied_level > int(last["level"]):
                due, due_reason = True, "escalation"
                due_at = (
                    min(level_instant, repeat_instant)
                    if moment >= repeat_instant
                    else level_instant
                )
            elif moment >= repeat_instant:
                due, due_reason, due_at = True, "repeat", repeat_instant
            else:
                candidates = [repeat_instant]
                # A threshold crossing only brings the reminder forward
                # when it escalates past the level last sent; after a
                # part-payment drops the implied level, the repeat
                # instant alone governs.
                if implied_level < ESCALATION_LEVELS[-1][0] and implied_level + 1 > int(
                    last["level"]
                ):
                    candidates.append(
                        due_moment + timedelta(days=_threshold_days(implied_level + 1))
                    )
                next_due_at = min(candidates)
    elif due_moment is not None:
        next_due_at = due_moment + timedelta(days=_threshold_days(1))

    return {
        "customer_code": str(balance["customer_code"]),
        "name": str(register["name"]),
        "contact": str(register["contact"]),
        "blocked": bool(register["blocked"]),
        "balance_cents": int(balance["balance_cents"]),
        "deposit_held_cents": int(balance["deposit_held_cents"]),
        **buckets,
        "overdue_cents": overdue_cents,
        "oldest_due_at": oldest_due_at,
        "oldest_age_days": max(0, raw_age_days) if raw_age_days is not None else None,
        "implied_level": implied_level,
        "implied_level_name": implied_name,
        "reminders_sent": len(sent),
        "last_reminder": (
            {
                "id": last["id"],
                "level": last["level"],
                "level_name": last["level_name"],
                "channel": last["channel"],
                "sent_at": last["sent_at"],
            }
            if last is not None
            else None
        ),
        "due": due,
        "due_reason": due_reason,
        "level": implied_level if due else None,
        "level_name": implied_name if due else None,
        "due_at": format_instant(due_at) if due_at is not None else None,
        "next_due_at": format_instant(next_due_at) if next_due_at is not None else None,
    }


def reminder_schedule(
    store: Store,
    as_of: Instant | None = None,
    *,
    repeat_days: int = 14,
) -> dict[str, Any]:
    """Read-only reminder position for every customer who owes money.

    Rows cover positive balances only, in code order; ``due`` lists the
    customers to chase now, highest level first, then oldest debt,
    then code. Bucket figures are the receivables-aging allocation, so
    they sum to each balance and deposit custody is reported separately
    and never chased. ``unreadable_records`` counts sent-reminder
    markers that could not be read; they suppress nothing.
    """
    repeat = checked_repeat_days(repeat_days)
    # stored_moment, not the reports helper: fractional seconds and a
    # broken/offset-less tzinfo refuse typed instead of truncating or
    # crashing raw, exactly as record and summary instants do.
    moment = markers.stored_moment(as_of, field="as_of")
    as_of_text = format_instant(moment)
    register = {
        str(row["code"]): row
        for row in store.fetch_all(
            "SELECT id, code, name, contact, blocked FROM customers ORDER BY code"
        )
    }
    aging = {
        str(row["customer_code"]): row for row in receivables_aging(store, moment)["customers"]
    }
    reminders, unreadable = _reminders(store)
    sent_by_customer: dict[str, list[dict[str, Any]]] = {}
    for reminder in reminders:
        sent_by_customer.setdefault(str(reminder["customer_code"]), []).append(reminder)
    rows = [
        schedule_row(
            register[str(balance["customer_code"])],
            balance,
            aging.get(str(balance["customer_code"])),
            sent_by_customer.get(str(balance["customer_code"]), []),
            moment,
            repeat,
        )
        for balance in customer_balances(store, only_outstanding=True)
    ]
    due = sorted(
        (row for row in rows if row["due"]),
        key=lambda row: (
            -int(row["level"]),
            -int(row["oldest_age_days"] or 0),
            row["customer_code"],
        ),
    )
    return {
        "as_of": as_of_text,
        "repeat_days": repeat,
        "customers": rows,
        "due": due,
        "totals": {
            "customer_count": len(rows),
            "balance_cents": sum(int(row["balance_cents"]) for row in rows),
            "overdue_cents": sum(int(row["overdue_cents"]) for row in rows),
            "due_count": len(due),
            "due_balance_cents": sum(int(row["balance_cents"]) for row in due),
            "due_overdue_cents": sum(int(row["overdue_cents"]) for row in due),
            "due_by_level": {
                name: sum(1 for row in due if row["level"] == level)
                for level, name, _days in ESCALATION_LEVELS
            },
        },
        "unreadable_records": unreadable,
    }
