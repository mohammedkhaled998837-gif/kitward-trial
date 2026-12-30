"""Booking quality cohort: bookings loaded and scored exactly.

The loading and scoring layer behind ``booking_quality``: the
created cohort with lines, confirmation audit and money in four
set-based queries, each booking shaped into an entry whose exact
component fractions, band and reasons the report layer only totals.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.store import Store
from kitward.timeparse import parse_instant

GRACE_SECONDS = 2 * 3600
_FULL_LATE_SECONDS = 48 * 3600
BANDS = ("excellent", "good", "fair", "poor", "critical")
COMPONENTS = (
    *("completion", "checkout_punctuality", "return_punctuality"),
    *("condition", "settlement", "quote_accuracy"),
)
_COMPLETION_POINTS = {
    "returned": 30,
    "out": 18,
    "confirmed_pending": 12,
    "draft_pending": 6,
    "cancelled": 0,
    "expired": 0,
}


def _punctuality(delay_seconds: int) -> Fraction:
    """Share of punctuality points kept for one signed delay."""
    if delay_seconds <= GRACE_SECONDS:
        return Fraction(1)
    if delay_seconds >= _FULL_LATE_SECONDS:
        return Fraction(0)
    span = _FULL_LATE_SECONDS - GRACE_SECONDS
    return 1 - Fraction(delay_seconds - GRACE_SECONDS, span)


def _band(score: Fraction) -> str:
    for floor, name in ((90, "excellent"), (75, "good"), (55, "fair"), (35, "poor")):
        if score >= floor:
            return name
    return "critical"


def cohort(store: Store, condition: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Bookings with lines, audit and money, in four set-based queries.

    ``condition`` is a fixed literal chosen by the caller in
    ``booking_quality``; every value travels as a bound parameter.
    """
    reservations = store.fetch_all(
        "SELECT r.id, r.status, r.starts_at, r.ends_at, r.created_at, "  # noqa: S608
        "r.quoted_cents, r.deposit_cents, c.code AS customer_code, "
        "c.name AS customer_name, c.blocked, rt.id AS rental_id, "
        "rt.checked_out_at, rt.due_at, rt.returned_at, "
        "rt.deposit_held_cents FROM reservations r "
        "JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN rentals rt ON rt.reservation_id = r.id "
        f"WHERE {condition} ORDER BY r.created_at, r.id",
        params,
    )
    if not reservations:
        return []
    ids = [int(row["id"]) for row in reservations]
    marks = ", ".join("?" for _ in ids)
    lines = store.fetch_all(
        "SELECT l.reservation_id, a.code AS asset_code, d.code AS depot_code, "  # noqa: S608
        "g.code AS category_code FROM reservation_lines l "
        "JOIN assets a ON a.id = l.asset_id JOIN depots d ON d.id = a.depot_id "
        "JOIN categories g ON g.id = a.category_id "
        f"WHERE l.reservation_id IN ({marks}) ORDER BY d.code, a.code",
        tuple(ids),
    )
    audits = store.fetch_all(
        "SELECT entity_id FROM audit_log WHERE entity = 'reservation' "  # noqa: S608
        f"AND action = 'reservation.confirmed' AND entity_id IN ({marks})",
        tuple(ids),
    )
    money = store.fetch_all(
        "SELECT rt.reservation_id, COALESCE(ch.billed, 0) AS billed_cents, "  # noqa: S608
        "COALESCE(ch.rental, 0) AS rental_cents, COALESCE(ch.damage, 0) AS damage_cents, "
        "COALESCE(ch.cleaning, 0) AS cleaning_cents, COALESCE(ch.late, 0) AS late_cents, "
        "COALESCE(pay.cash, 0) AS cash_cents, COALESCE(pay.writeoff, 0) AS writeoff_cents, "
        "COALESCE(pay.deposit_refunded, 0) AS deposit_refunded_cents FROM rentals rt "
        "LEFT JOIN (SELECT rental_id, SUM(amount_cents) AS billed, "
        "SUM(CASE WHEN kind = 'rental' THEN amount_cents ELSE 0 END) AS rental, "
        "SUM(CASE WHEN kind = 'damage' THEN amount_cents ELSE 0 END) AS damage, "
        "SUM(CASE WHEN kind = 'cleaning' THEN amount_cents ELSE 0 END) AS cleaning, "
        "SUM(CASE WHEN kind = 'late' THEN amount_cents ELSE 0 END) AS late "
        "FROM charges GROUP BY rental_id) ch ON ch.rental_id = rt.id "
        "LEFT JOIN (SELECT rental_id, SUM(CASE WHEN kind = 'payment' THEN amount_cents "
        "WHEN kind = 'refund' AND lower(note) NOT LIKE 'deposit refund%' "
        "THEN -amount_cents ELSE 0 END) AS cash, "
        "SUM(CASE WHEN kind = 'writeoff' THEN amount_cents ELSE 0 END) AS writeoff, "
        "SUM(CASE WHEN kind = 'refund' AND lower(note) LIKE 'deposit refund%' "
        "THEN amount_cents ELSE 0 END) AS deposit_refunded "
        "FROM payments GROUP BY rental_id) pay ON pay.rental_id = rt.id "
        f"WHERE rt.reservation_id IN ({marks})",
        tuple(ids),
    )
    lines_by: dict[int, list[Any]] = {}
    for line in lines:
        lines_by.setdefault(int(line["reservation_id"]), []).append(line)
    confirmed_audited = {int(row["entity_id"]) for row in audits}
    money_by = {int(row["reservation_id"]): row for row in money}
    return [_entry(row, lines_by, confirmed_audited, money_by) for row in reservations]


def _entry(
    row: Any,
    lines_by: dict[int, list[Any]],
    confirmed_audited: set[int],
    money_by: dict[int, Any],
) -> dict[str, Any]:
    reservation_id = int(row["id"])
    status = str(row["status"])
    own_lines = lines_by.get(reservation_id, [])
    has_rental = row["rental_id"] is not None
    returned_at = (
        parse_instant(str(row["returned_at"]), field="returned_at")
        if row["returned_at"] is not None
        else None
    )
    if returned_at is not None:
        outcome = "returned"
    elif has_rental:
        outcome = "out"
    elif status in ("cancelled", "expired"):
        outcome = status
    elif status in ("confirmed", "fulfilled"):
        outcome = "confirmed_pending"
    else:
        outcome = "draft_pending"
    created = parse_instant(str(row["created_at"]), field="created_at")
    starts = parse_instant(str(row["starts_at"]), field="starts_at")
    checked_out = (
        parse_instant(str(row["checked_out_at"]), field="checked_out_at") if has_rental else None
    )
    due = parse_instant(str(row["due_at"]), field="due_at") if has_rental else None
    own = money_by.get(reservation_id)

    def cents(key: str) -> int:
        return int(own[key]) if own else 0

    quoted = int(row["quoted_cents"])
    billed, cash, writeoff = cents("billed_cents"), cents("cash_cents"), cents("writeoff_cents")
    friction = max(0, cents("damage_cents") + cents("cleaning_cents"))
    checkout_delay = int((checked_out - starts).total_seconds()) if checked_out else None
    return_late = int((returned_at - due).total_seconds()) if returned_at and due else None

    earned: dict[str, Fraction | None] = dict.fromkeys(COMPONENTS)
    earned["completion"] = Fraction(_COMPLETION_POINTS[outcome])
    if checkout_delay is not None:
        earned["checkout_punctuality"] = 10 * _punctuality(checkout_delay)
    if return_late is not None:
        earned["return_punctuality"] = 10 * _punctuality(return_late)
    if outcome == "returned":
        if quoted > 0:
            earned["condition"] = 20 * max(Fraction(0), 1 - Fraction(friction, quoted))
        else:
            earned["condition"] = Fraction(20 if friction == 0 else 0)
        if billed > 0:
            cash_ratio = min(Fraction(1), Fraction(max(0, cash), billed))
            writeoff_ratio = min(Fraction(1), Fraction(writeoff, billed))
            earned["settlement"] = 20 * cash_ratio * (1 - writeoff_ratio)
    if has_rental and quoted > 0:
        variance = abs(cents("rental_cents") - quoted)
        earned["quote_accuracy"] = 10 * max(Fraction(0), 1 - Fraction(variance, quoted))
    maxima = dict(zip(COMPONENTS, (30, 10, 10, 20, 20, 10), strict=True))
    applicable = [name for name in COMPONENTS if earned[name] is not None]
    total_earned: Fraction = sum((earned[name] or Fraction(0) for name in applicable), Fraction(0))
    score: Fraction = 100 * total_earned / sum(maxima[name] for name in applicable)

    outstanding = billed - cash - writeoff
    deposit_held = int(row["deposit_held_cents"] or 0)
    deposit_refunded = cents("deposit_refunded_cents")
    confirmed = status in ("confirmed", "fulfilled") or has_rental
    missing_audit = confirmed and reservation_id not in confirmed_audited
    flags = [
        (outcome in ("cancelled", "expired", "draft_pending", "confirmed_pending"), outcome),
        (outcome == "out", "still_out"),
        (checkout_delay is not None and checkout_delay > GRACE_SECONDS, "late_checkout"),
        (return_late is not None and return_late > GRACE_SECONDS, "late_return"),
        (cents("damage_cents") > 0, "damage_charges"),
        (cents("cleaning_cents") > 0, "cleaning_charges"),
        (cents("late_cents") > 0, "late_charges"),
        (outcome == "returned" and outstanding > 0, "unpaid_balance"),
        (writeoff > 0, "writeoff"),
        (has_rental and quoted > 0 and cents("rental_cents") != quoted, "quote_variance"),
        (outcome == "returned" and deposit_held > deposit_refunded, "deposit_not_refunded"),
        (not own_lines, "no_lines"),
        (bool(row["blocked"]), "blocked_customer"),
        (missing_audit, "missing_confirmation_audit"),
    ]
    reasons = [name for applies, name in flags if applies]

    entry: dict[str, Any] = dict(reservation_id=reservation_id, status=status)
    entry.update(customer_code=str(row["customer_code"]), outcome=outcome)
    entry.update(customer_name=str(row["customer_name"]), blocked=bool(row["blocked"]))
    entry.update(band=_band(score), score=score, earned=earned, maxima=maxima)
    entry.update(provisional=outcome in ("out", "confirmed_pending", "draft_pending"))
    entry.update(asset_codes=[str(line["asset_code"]) for line in own_lines])
    entry.update(depot_code=str(own_lines[0]["depot_code"]) if own_lines else None)
    entry.update(category_code=str(own_lines[0]["category_code"]) if own_lines else None)
    entry.update(created_at=created, starts_at=starts, checked_out_at=checked_out)
    entry.update(due_at=due, returned_at=returned_at, reasons=reasons)
    entry.update(lead_seconds=int((starts - created).total_seconds()))
    entry.update(checkout_delay_seconds=checkout_delay, return_late_seconds=return_late)
    entry.update(quoted_cents=quoted, deposit_cents=int(row["deposit_cents"]))
    entry.update(billed_cents=billed, rental_cents=cents("rental_cents"))
    entry.update(damage_cents=cents("damage_cents"), cleaning_cents=cents("cleaning_cents"))
    entry.update(late_cents=cents("late_cents"), cash_cents=cash)
    entry.update(writeoff_cents=writeoff, outstanding_cents=outstanding)
    entry.update(deposit_held_cents=deposit_held, deposit_refunded_cents=deposit_refunded)
    entry.update(missing_confirmation_audit=missing_audit)
    return entry
