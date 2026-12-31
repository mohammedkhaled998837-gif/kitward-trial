"""Discount effectiveness cohort loading: bookings with lines, audit
and money, shaped into per-booking entries."""

from __future__ import annotations

from typing import Any

from kitward.discount_effectiveness_scoring import percent as _percent
from kitward.ledger_rows import owed_extra_cents, owed_outstanding
from kitward.pricing import GRACE
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant
from kitward.trend_support import booking_cohort
from kitward.trend_support import discount_band as _band

_QUERIES = (
    "SELECT r.id, r.status, r.starts_at, r.ends_at, r.created_at, r.quoted_cents, "
    "c.code AS customer_code, EXISTS (SELECT 1 FROM rentals rt "
    "WHERE rt.reservation_id = r.id) AS has_rental, EXISTS (SELECT 1 FROM rentals rt "
    "WHERE rt.reservation_id = r.id AND rt.returned_at IS NOT NULL) AS any_returned "
    "FROM reservations r JOIN customers c ON c.id = r.customer_id "
    "WHERE {condition} ORDER BY r.created_at, r.id",
    "SELECT l.reservation_id, l.daily_rate_cents, a.code AS asset_code, d.code AS "
    "depot_code, g.code AS category_code FROM reservation_lines l "
    "JOIN assets a ON a.id = l.asset_id JOIN depots d ON d.id = a.depot_id "
    "JOIN categories g ON g.id = a.category_id "
    "WHERE l.reservation_id IN ({marks}) ORDER BY d.code, a.code",
    "SELECT rt.reservation_id, COALESCE(ch.billed, 0) AS billed_cents, "
    "COALESCE(ch.rental, 0) AS rental_cents, COALESCE(pay.cash, 0) AS cash_cents, "
    "COALESCE(pay.writeoff, 0) AS writeoff_cents FROM "
    "(SELECT DISTINCT reservation_id FROM rentals) rt LEFT JOIN "
    "(SELECT r2.reservation_id AS reservation_id, SUM(ch2.amount_cents) AS billed, "
    "SUM(CASE WHEN ch2.kind = 'rental' THEN ch2.amount_cents ELSE 0 END) AS rental "
    "FROM charges ch2 JOIN rentals r2 ON r2.id = ch2.rental_id GROUP BY r2.reservation_id) "
    "ch ON ch.reservation_id = rt.reservation_id LEFT JOIN "
    "(SELECT r3.reservation_id AS reservation_id, SUM(CASE WHEN p.kind = 'payment' "
    "THEN p.amount_cents WHEN p.kind = 'refund' AND lower(p.note) NOT LIKE "
    "'deposit refund%' THEN -p.amount_cents ELSE 0 END) AS cash, "
    "SUM(CASE WHEN p.kind = 'writeoff' THEN p.amount_cents ELSE 0 END) AS writeoff "
    "FROM payments p JOIN rentals r3 ON r3.id = p.rental_id GROUP BY r3.reservation_id) "
    "pay ON pay.reservation_id = rt.reservation_id WHERE rt.reservation_id IN ({marks})",
)


def cohort(store: Store, condition: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Bookings with lines, audit and money; condition is a fixed
    literal from the report module, values bound parameters."""
    return booking_cohort(store, condition, params, _QUERIES, entry)


def entry(
    row: Any, lines_by: dict[int, list[Any]], confirmed: set[int], money_by: dict[int, Any]
) -> dict[str, Any]:
    reservation_id, status = int(row["id"]), str(row["status"])
    own_lines, has_rental = lines_by.get(reservation_id, []), bool(row["has_rental"])
    if row["any_returned"]:
        outcome = "returned"
    elif has_rental:
        outcome = "out"
    elif status in ("cancelled", "expired"):
        outcome = status
    else:
        outcome = "confirmed_pending" if status in ("confirmed", "fulfilled") else "draft_pending"
    starts = parse_instant(str(row["starts_at"]), field="starts_at")
    ends = parse_instant(str(row["ends_at"]), field="ends_at")
    days = billable_days(starts, ends, grace=GRACE)
    list_cents = sum(int(line["daily_rate_cents"]) for line in own_lines) * days
    quoted = int(row["quoted_cents"])
    discount = list_cents - quoted
    own = money_by.get(reservation_id)

    def cents(key: str) -> int:
        return int(own[key]) if own else 0

    billed, realized = cents("billed_cents"), cents("rental_cents")
    cash, writeoff = cents("cash_cents"), cents("writeoff_cents")
    tax = owed_extra_cents(own) if own else 0
    shaped: dict[str, Any] = dict(reservation_id=reservation_id, status=status, outcome=outcome)
    shaped.update(customer_code=str(row["customer_code"]), created_at=str(row["created_at"]))
    ever = reservation_id in confirmed or status in ("confirmed", "fulfilled") or has_rental
    shaped.update(
        ever_confirmed=ever, provisional=outcome in ("out", "confirmed_pending", "draft_pending")
    )
    shaped.update(asset_codes=[str(line["asset_code"]) for line in own_lines])
    shaped.update(depot_code=str(own_lines[0]["depot_code"]) if own_lines else None)
    shaped.update(category_code=str(own_lines[0]["category_code"]) if own_lines else None)
    shaped.update(billable_days=days, lines=len(own_lines), line_days=days * len(own_lines))
    shaped.update(list_cents=list_cents, quoted_cents=quoted, discount_cents=discount)
    shaped.update(discount_percent=_percent(discount, list_cents), band=_band(list_cents, discount))
    shaped.update(realized_cents=realized, other_charges_cents=billed - realized)
    shaped.update(tax_cents=tax, billed_cents=billed, cash_cents=cash, writeoff_cents=writeoff)
    shaped.update(outstanding_cents=owed_outstanding(billed, tax, cash + writeoff))
    return shaped


__all__ = ["cohort", "entry"]
