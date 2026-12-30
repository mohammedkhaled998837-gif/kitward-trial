"""History loading for customer churn-risk scoring.

Set-based per-customer aggregates and completed-return instants at
an evaluation moment, split from :mod:`kitward.customer_churn_risk`
so scoring and report assembly stay separate from loading.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def history(store: Store, moment: datetime, window_days: int) -> tuple[list[dict[str, Any]], int]:
    """Per-customer aggregates at an instant, set-based, no fan-out."""
    as_of = format_instant(moment)
    recent_start = format_instant(moment - timedelta(days=window_days))
    prior_start = format_instant(moment - timedelta(days=2 * window_days))
    trailing_start = format_instant(moment - timedelta(days=365))
    rows = store.fetch_all(
        "WITH rentals_by_customer AS ("
        " SELECT res.customer_id AS customer_id,"
        " COUNT(CASE WHEN r.returned_at IS NOT NULL AND r.returned_at <= ?"
        "  THEN 1 END) AS completed_rentals,"
        " MAX(CASE WHEN r.returned_at <= ? THEN r.returned_at END) AS last_returned_at,"
        " COUNT(CASE WHEN r.returned_at IS NOT NULL AND r.returned_at > ?"
        "  AND r.returned_at <= ? THEN 1 END) AS completed_recent,"
        " COUNT(CASE WHEN r.returned_at IS NOT NULL AND r.returned_at > ?"
        "  AND r.returned_at <= ? THEN 1 END) AS completed_prior,"
        " COUNT(CASE WHEN r.checked_out_at <= ?"
        "  AND (r.returned_at IS NULL OR r.returned_at > ?) THEN 1 END) AS rentals_out"
        " FROM rentals r JOIN reservations res ON res.id = r.reservation_id"
        " GROUP BY res.customer_id),"
        " charges_by_customer AS ("
        " SELECT res.customer_id AS customer_id,"
        " COALESCE(SUM(ch.amount_cents), 0) AS spend_cents,"
        " COALESCE(SUM(CASE WHEN ch.amount_cents > 0 THEN ch.amount_cents END), 0)"
        "  AS gross_cents,"
        " COALESCE(SUM(CASE WHEN ch.kind IN ('late', 'damage', 'cleaning')"
        "  THEN ch.amount_cents END), 0) AS friction_cents,"
        " COALESCE(SUM(CASE WHEN ch.created_at > ? THEN ch.amount_cents END), 0)"
        "  AS spend_recent_cents,"
        " COALESCE(SUM(CASE WHEN ch.created_at > ? AND ch.created_at <= ?"
        "  THEN ch.amount_cents END), 0) AS spend_prior_cents,"
        " COALESCE(SUM(CASE WHEN ch.created_at > ? THEN ch.amount_cents END), 0)"
        "  AS spend_trailing_cents"
        " FROM charges ch JOIN rentals r ON r.id = ch.rental_id"
        " JOIN reservations res ON res.id = r.reservation_id"
        " WHERE ch.created_at <= ? AND r.checked_out_at <= ?"
        " GROUP BY res.customer_id),"
        " settlements AS ("
        " SELECT customer_id, COALESCE(SUM(CASE"
        "  WHEN kind = 'refund' AND lower(note) LIKE 'deposit refund%' THEN 0"
        "  WHEN kind IN ('payment', 'writeoff') THEN amount_cents"
        "  WHEN kind = 'refund' THEN -amount_cents ELSE 0 END), 0) AS settled_cents"
        " FROM payments WHERE created_at <= ? GROUP BY customer_id),"
        " upcoming AS ("
        " SELECT customer_id, COUNT(*) AS bookings FROM reservations"
        " WHERE status = 'confirmed' AND starts_at > ? GROUP BY customer_id)"
        " SELECT c.code AS customer_code, c.name AS name, c.contact AS contact,"
        " c.blocked AS blocked, c.created_at AS registered_at,"
        " COALESCE(rb.completed_rentals, 0) AS completed_rentals,"
        " rb.last_returned_at AS last_returned_at,"
        " COALESCE(rb.completed_recent, 0) AS completed_recent,"
        " COALESCE(rb.completed_prior, 0) AS completed_prior,"
        " COALESCE(rb.rentals_out, 0) AS rentals_out,"
        " COALESCE(cb.spend_cents, 0) AS spend_cents,"
        " COALESCE(cb.gross_cents, 0) AS gross_cents,"
        " COALESCE(cb.friction_cents, 0) AS friction_cents,"
        " COALESCE(cb.spend_recent_cents, 0) AS spend_recent_cents,"
        " COALESCE(cb.spend_prior_cents, 0) AS spend_prior_cents,"
        " COALESCE(cb.spend_trailing_cents, 0) AS spend_trailing_cents,"
        " COALESCE(st.settled_cents, 0) AS settled_cents,"
        " COALESCE(up.bookings, 0) AS upcoming_bookings"
        " FROM customers c"
        " LEFT JOIN rentals_by_customer rb ON rb.customer_id = c.id"
        " LEFT JOIN charges_by_customer cb ON cb.customer_id = c.id"
        " LEFT JOIN settlements st ON st.customer_id = c.id"
        " LEFT JOIN upcoming up ON up.customer_id = c.id"
        " WHERE c.created_at <= ? ORDER BY c.code",
        (
            as_of,
            as_of,
            recent_start,
            as_of,
            prior_start,
            recent_start,
            as_of,
            as_of,
            recent_start,
            prior_start,
            recent_start,
            trailing_start,
            as_of,
            as_of,
            as_of,
            as_of,
            as_of,
        ),
    )
    excluded = store.fetch_one("SELECT COUNT(*) AS n FROM customers WHERE created_at > ?", (as_of,))
    return rows, int(excluded["n"]) if excluded else 0


def return_instants(store: Store, as_of_text: str) -> dict[str, list[datetime]]:
    rows = store.fetch_all(
        "SELECT c.code AS customer_code, r.returned_at AS returned_at"
        " FROM rentals r JOIN reservations res ON res.id = r.reservation_id"
        " JOIN customers c ON c.id = res.customer_id"
        " WHERE r.returned_at IS NOT NULL AND r.returned_at <= ?"
        " ORDER BY c.code, r.returned_at, r.id",
        (as_of_text,),
    )
    instants: dict[str, list[datetime]] = {}
    for row in rows:
        instants.setdefault(str(row["customer_code"]), []).append(
            parse_instant(str(row["returned_at"]), field="returned_at")
        )
    return instants
