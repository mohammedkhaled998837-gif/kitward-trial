"""Per-customer history loading for the customer value matrix."""

from __future__ import annotations

from typing import Any

from kitward.store import Store


def history(
    store: Store, as_of_text: str, recent_start: str, prior_start: str
) -> list[dict[str, Any]]:
    """Per-customer matrix inputs at an instant, set-based subqueries."""
    return store.fetch_all(
        "SELECT c.code AS customer_code, c.name AS name, c.contact AS contact, "
        "c.blocked AS blocked, c.created_at AS created_at, "
        "(SELECT COUNT(*) FROM rentals r JOIN reservations res "
        "ON res.id = r.reservation_id WHERE res.customer_id = c.id "
        "AND r.checked_out_at <= ? AND r.returned_at IS NOT NULL "
        "AND r.returned_at <= ?) AS completed_rentals, "
        "(SELECT MIN(r.checked_out_at) FROM rentals r JOIN reservations res "
        "ON res.id = r.reservation_id WHERE res.customer_id = c.id "
        "AND r.checked_out_at <= ? AND r.returned_at IS NOT NULL "
        "AND r.returned_at <= ?) AS first_completed_checkout_at, "
        "(SELECT MAX(r.returned_at) FROM rentals r JOIN reservations res "
        "ON res.id = r.reservation_id WHERE res.customer_id = c.id "
        "AND r.returned_at <= ?) AS last_returned_at, "
        "COALESCE((SELECT SUM(ch.amount_cents) FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE res.customer_id = c.id AND r.checked_out_at <= ? "
        "AND ch.created_at <= ?), 0) AS value_cents, "
        "COALESCE((SELECT SUM(ch.amount_cents) FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE res.customer_id = c.id AND r.checked_out_at <= ? "
        "AND ch.created_at > ? AND ch.created_at <= ?), 0) AS recent_cents, "
        "COALESCE((SELECT SUM(ch.amount_cents) FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE res.customer_id = c.id AND r.checked_out_at <= ? "
        "AND ch.created_at > ? AND ch.created_at <= ?), 0) AS prior_cents, "
        "COALESCE((SELECT SUM(ch.amount_cents) FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE res.customer_id = c.id AND r.checked_out_at <= ? "
        "AND ch.created_at <= ? AND ch.amount_cents > 0), 0) AS gross_cents, "
        "COALESCE((SELECT -SUM(ch.amount_cents) FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE res.customer_id = c.id AND r.checked_out_at <= ? "
        "AND ch.created_at <= ? AND ch.amount_cents < 0), 0) AS credits_cents, "
        "COALESCE((SELECT SUM(ch.amount_cents) FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE res.customer_id = c.id AND r.checked_out_at <= ? "
        "AND ch.created_at <= ? "
        "AND ch.kind IN ('late', 'damage', 'cleaning')), 0) AS friction_cents, "
        "COALESCE((SELECT SUM(CASE WHEN p.kind = 'payment' THEN p.amount_cents "
        "WHEN p.kind = 'refund' AND lower(p.note) NOT LIKE 'deposit refund%' "
        "THEN -p.amount_cents ELSE 0 END) FROM payments p "
        "WHERE p.customer_id = c.id AND p.created_at <= ?), 0) AS cash_cents, "
        "COALESCE((SELECT SUM(p.amount_cents) FROM payments p "
        "WHERE p.customer_id = c.id AND p.created_at <= ? "
        "AND p.kind = 'writeoff'), 0) AS writeoff_cents "
        "FROM customers c WHERE c.created_at <= ? ORDER BY c.code",
        (
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            recent_start,
            as_of_text,
            as_of_text,
            prior_start,
            recent_start,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
            as_of_text,
        ),
    )
