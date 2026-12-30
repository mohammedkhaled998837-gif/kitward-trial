"""Sent-reminder markers and escalation levels for payment reminders."""

from __future__ import annotations

from typing import Any

from kitward import markers
from kitward.errors import KitwardError
from kitward.store import Store
from kitward.timeparse import format_instant

SENT_ACTION = "payment_reminder.sent"
CHANNELS = ("email", "phone", "letter", "sms", "in_person")
# (level, name, whole days overdue at which the level is reached)
ESCALATION_LEVELS = (
    (1, "gentle", 1),
    (2, "firm", 14),
    (3, "final", 30),
    (4, "collections", 60),
)


def level_for_age(age_days: int) -> tuple[int, str | None]:
    """The escalation level an oldest-debt age has reached; 0 if current."""
    level, name = 0, None
    for candidate, candidate_name, threshold in ESCALATION_LEVELS:
        if age_days >= threshold:
            level, name = candidate, candidate_name
    return level, name


def threshold_days(level: int) -> int:
    return next(days for candidate, _name, days in ESCALATION_LEVELS if candidate == level)


def reminders(store: Store) -> tuple[list[dict[str, Any]], int]:
    """Every readable sent reminder, oldest first, plus the unreadable count."""
    rows = store.fetch_all(
        """
        SELECT a.id AS id, a.actor AS actor, a.entity_id AS customer_id,
               a.detail AS detail, a.created_at AS created_at,
               cu.code AS customer_code, cu.name AS name
        FROM audit_log a
        LEFT JOIN customers cu ON cu.id = a.entity_id
        WHERE a.action = ? AND a.entity = 'customer'
        ORDER BY a.id
        """,
        (SENT_ACTION,),
    )
    sent: list[dict[str, Any]] = []
    unreadable = 0
    for row in rows:
        detail = markers.parse_detail(row)
        reminder = readable_reminder(row, detail)
        if reminder is None:
            unreadable += 1
        else:
            sent.append(reminder)
    sent.sort(key=lambda item: (str(item["sent_at"]), int(item["id"])))
    return sent, unreadable


def readable_reminder(row: dict[str, Any], detail: dict[str, Any] | None) -> dict[str, Any] | None:
    if detail is None or row["customer_code"] is None:
        return None
    level = detail.get("level")
    if (
        isinstance(level, bool)
        or not isinstance(level, int)
        or level not in {candidate for candidate, _name, _days in ESCALATION_LEVELS}
    ):
        return None
    sent_at = detail.get("sent_at")
    balance = detail.get("balance_cents")
    overdue = detail.get("overdue_cents")
    if not isinstance(sent_at, str) or not isinstance(balance, int) or isinstance(balance, bool):
        return None
    if not isinstance(overdue, int) or isinstance(overdue, bool):
        return None
    try:
        sent_moment = markers.stored_moment(sent_at, field="sent_at")
    except KitwardError:  # unreadable marker: counted, never guessed at
        return None
    return {
        "id": int(row["id"]),
        "customer_code": str(row["customer_code"]),
        "name": str(row["name"]),
        "level": level,
        "level_name": next(
            name for candidate, name, _days in ESCALATION_LEVELS if candidate == level
        ),
        "channel": detail.get("channel"),
        "sent_at": format_instant(sent_moment),
        "sent_by": str(row["actor"]),
        "balance_cents": balance,
        "overdue_cents": overdue,
        "oldest_due_at": detail.get("oldest_due_at"),
        "oldest_age_days": detail.get("oldest_age_days"),
        "note": detail.get("note", ""),
    }
