"""Deposit aging support: validation, buckets and cohort loading."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_report_support import evaluation_instant as evaluation_instant
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.validation import require_code

Instant = datetime | str

BUCKETS = ("days_0_7", "days_8_30", "days_31_60", "days_61_90", "days_over_90", "unknown")

# The ledger's deposit-refund marker; matched case-insensitively there
# and here, so both recover the same refunded total.
REFUND_MARKER = "deposit refund%"


def bucket(age_days: int | None) -> str:
    if age_days is None:
        return "unknown"
    if age_days <= 7:
        return "days_0_7"
    if age_days <= 30:
        return "days_8_30"
    if age_days <= 60:
        return "days_31_60"
    if age_days <= 90:
        return "days_61_90"
    return "days_over_90"


def customer_filter(store: Store, customer_code: str | None) -> str | None:
    if customer_code is None:
        return None
    code = require_code(customer_code, field="customer_code")
    row = store.fetch_one("SELECT code FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
    return code


def load(store: Store, code: str | None) -> list[dict[str, Any]]:
    """Every rental that took a deposit, with its refund totals."""
    return store.fetch_all(
        """
        SELECT rt.id AS rental_id, rt.checked_out_at, rt.due_at,
               rt.returned_at, rt.status, rt.deposit_held_cents,
               cu.code AS customer_code, cu.name AS customer_name,
               cu.blocked AS blocked,
               COALESCE((
                   SELECT SUM(p.amount_cents) FROM payments p
                   WHERE p.rental_id = rt.id AND p.kind = 'refund'
                     AND lower(p.note) LIKE ?
               ), 0) AS refunded_cents,
               COALESCE((
                   SELECT COUNT(*) FROM payments p
                   WHERE p.rental_id = rt.id AND p.kind = 'refund'
                     AND lower(p.note) LIKE ?
               ), 0) AS refund_count,
               (
                   SELECT MAX(p.created_at) FROM payments p
                   WHERE p.rental_id = rt.id AND p.kind = 'refund'
                     AND lower(p.note) LIKE ?
               ) AS last_refund_recorded_at
        FROM rentals rt
        JOIN reservations r ON r.id = rt.reservation_id
        JOIN customers cu ON cu.id = r.customer_id
        WHERE rt.deposit_held_cents > 0
          AND (? IS NULL OR cu.code = ?)
        ORDER BY rt.id
        """,
        (REFUND_MARKER, REFUND_MARKER, REFUND_MARKER, code, code),
    )
