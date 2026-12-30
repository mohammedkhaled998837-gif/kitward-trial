"""Customer notifications: the inbox other features write into.

Notifications are how asynchronous outcomes reach a customer: a
waitlist promotion or expiry today, other events later. The ``kind``
column is open text so a new event needs no migration, but every kind
written by the codebase is named in :data:`NOTIFICATION_KINDS`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_code

NOTIFICATION_KINDS = ("waitlist_promoted", "waitlist_expired", "waitlist_unavailable")

_NOTIFICATION_SELECT = (
    "SELECT n.id, c.code AS customer_code, n.kind, n.message, "
    "n.created_at, n.read_at FROM notifications AS n "
    "JOIN customers AS c ON c.id = n.customer_id "
)


def notify(conn: sqlite3.Connection, customer_id: int, kind: str, message: str) -> int:
    """Insert one unread notification inside the caller's transaction."""
    cursor = conn.execute(
        "INSERT INTO notifications(customer_id, kind, message, created_at, read_at) "
        "VALUES (?, ?, ?, ?, NULL)",
        (customer_id, kind, message, format_instant(utc_now())),
    )
    return int(cursor.lastrowid or 0)


def _notification_dict(store: Store, notification_id: int) -> dict[str, Any]:
    row = store.fetch_one(_NOTIFICATION_SELECT + "WHERE n.id = ?", (notification_id,))
    if row is None:
        raise NotFoundError(f"notification {notification_id} does not exist")
    return row


def list_notifications(
    store: Store, customer_code: str, unread_only: bool = False
) -> list[dict[str, Any]]:
    """One customer's notifications, oldest first.

    The customer must exist: a mistyped code returning an empty inbox
    would silently hide messages, so it is a not-found error instead.
    ``unread_only`` keeps only notifications with no ``read_at`` yet.
    """
    checked_customer = require_code(customer_code, field="customer_code")
    if not isinstance(unread_only, bool):
        raise ValidationError("unread_only must be true or false", code="bad_bool")
    customer = store.fetch_one("SELECT id FROM customers WHERE code = ?", (checked_customer,))
    if customer is None:
        raise NotFoundError(f"customer {checked_customer!r} does not exist")
    return store.fetch_all(
        _NOTIFICATION_SELECT + "WHERE n.customer_id = ? AND (? = 0 OR n.read_at IS NULL) "
        "ORDER BY n.created_at, n.id",
        (customer["id"], 1 if unread_only else 0),
    )


def mark_notification_read(store: Store, actor: str, notification_id: int) -> dict[str, Any]:
    """Mark one notification read, keeping the first read time.

    Reading an already-read notification is a no-op that returns it
    unchanged, so a customer opening their inbox twice never rewrites
    when they first saw the message. Only the transition is audited.
    """
    checked_actor = require_actor(actor)
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the value, and an id past the stored range never
    # reaches SQLite binding, where it would crash raw OverflowError.
    if (
        isinstance(notification_id, bool)
        or not isinstance(notification_id, int)
        or not (1 <= notification_id <= 2**63 - 1)
    ):
        raise ValidationError("notification_id must be a positive whole number", code="bad_int")
    checked_id = notification_id
    with store.transaction() as conn:
        row = store.fetch_one("SELECT id, read_at FROM notifications WHERE id = ?", (checked_id,))
        if row is None:
            raise NotFoundError(f"notification {checked_id} does not exist")
        if row["read_at"] is None:
            read_at = format_instant(utc_now())
            conn.execute(
                "UPDATE notifications SET read_at = ? WHERE id = ?",
                (read_at, checked_id),
            )
            store.audit(
                checked_actor,
                "notification.read",
                "notification",
                checked_id,
                f"read at {read_at}",
            )
        return _notification_dict(store, checked_id)
