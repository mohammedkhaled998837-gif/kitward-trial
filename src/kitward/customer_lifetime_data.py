"""Data loading for customer lifetime value.

Split from kitward.customer_lifetime at the loading seam: the
per-customer lifetime aggregates judged at an instant, set-based
with no join fan-out.
"""

from __future__ import annotations

from typing import Any

from kitward.ledger_rows import CHARGE_KINDS as _CHARGE_KINDS
from kitward.ledger_rows import merge_owed_extra
from kitward.store import Store


def _customer_rows(
    store: Store, as_of_text: str, trailing_text: str, prior_text: str
) -> list[dict[str, Any]]:
    """Per-customer lifetime aggregates, set-based with no join fan-out."""
    kind_columns = ", ".join(
        f"COALESCE(SUM(CASE WHEN ch.kind = '{kind}' THEN ch.amount_cents END), 0) AS {kind}_cents"
        for kind in _CHARGE_KINDS
    )
    coalesced = ", ".join(
        f"COALESCE({alias}.{field}, 0) AS {field}"
        for alias, fields in (
            (
                "ra",
                "rental_count completed_rentals rentals_out trailing_checkouts deposit_held_cents",
            ),
            (
                "ca",
                "charge_count charged_rental_count gross_cents credits_cents net_cents "
                "trailing_net_cents prior_net_cents rental_cents late_cents damage_cents "
                "cleaning_cents delivery_cents other_cents",
            ),
            (
                "pa",
                "payments_cents ordinary_refunds_cents writeoff_cents "
                "deposit_payments_cents deposit_refunds_cents",
            ),
        )
        for field in fields.split()
    )
    rows = store.fetch_all(
        f"""
        WITH rental_agg AS (
            SELECT res.customer_id AS customer_id, COUNT(*) AS rental_count,
                   SUM(CASE WHEN rt.returned_at IS NOT NULL AND rt.returned_at <= ?
                            THEN 1 ELSE 0 END) AS completed_rentals,
                   SUM(CASE WHEN rt.returned_at IS NULL OR rt.returned_at > ?
                            THEN 1 ELSE 0 END) AS rentals_out,
                   MIN(rt.checked_out_at) AS first_checkout_at,
                   MAX(rt.checked_out_at) AS last_checkout_at,
                   MAX(CASE WHEN rt.returned_at <= ? THEN rt.returned_at END)
                       AS last_returned_at,
                   SUM(CASE WHEN rt.checked_out_at > ? THEN 1 ELSE 0 END)
                       AS trailing_checkouts,
                   COALESCE(SUM(rt.deposit_held_cents), 0) AS deposit_held_cents
            FROM rentals rt JOIN reservations res ON res.id = rt.reservation_id
            WHERE rt.checked_out_at <= ? GROUP BY res.customer_id
        ),
        charge_agg AS (
            SELECT res.customer_id AS customer_id, COUNT(ch.id) AS charge_count,
                   COUNT(DISTINCT rt.id) AS charged_rental_count,
                   COALESCE(SUM(CASE WHEN ch.amount_cents > 0 THEN ch.amount_cents END), 0)
                       AS gross_cents,
                   COALESCE(SUM(CASE WHEN ch.amount_cents < 0 THEN -ch.amount_cents END), 0)
                       AS credits_cents,
                   COALESCE(SUM(ch.amount_cents), 0) AS net_cents,
                   COALESCE(SUM(CASE WHEN ch.created_at > ? THEN ch.amount_cents END), 0)
                       AS trailing_net_cents,
                   COALESCE(SUM(CASE WHEN ch.created_at > ? AND ch.created_at <= ?
                                     THEN ch.amount_cents END), 0) AS prior_net_cents,
                   {kind_columns}
            FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
            JOIN reservations res ON res.id = rt.reservation_id
            WHERE rt.checked_out_at <= ? AND ch.created_at <= ? GROUP BY res.customer_id
        ),
        payment_agg AS (
            SELECT customer_id,
                   COALESCE(SUM(CASE WHEN kind = 'payment' THEN amount_cents END), 0)
                       AS payments_cents,
                   COALESCE(SUM(CASE WHEN kind = 'refund'
                                      AND lower(note) NOT LIKE 'deposit refund%'
                                     THEN amount_cents END), 0) AS ordinary_refunds_cents,
                   COALESCE(SUM(CASE WHEN kind = 'writeoff' THEN amount_cents END), 0)
                       AS writeoff_cents,
                   COALESCE(SUM(CASE WHEN kind = 'deposit' THEN amount_cents END), 0)
                       AS deposit_payments_cents,
                   COALESCE(SUM(CASE WHEN kind = 'refund'
                                      AND lower(note) LIKE 'deposit refund%'
                                     THEN amount_cents END), 0) AS deposit_refunds_cents
            FROM payments WHERE created_at <= ? GROUP BY customer_id
        )
        SELECT cu.id AS customer_id, cu.code AS customer_code, cu.name AS name,
               cu.contact AS contact, cu.blocked AS blocked,
               cu.credit_limit_cents AS credit_limit_cents,
               cu.created_at AS registered_at, ra.first_checkout_at AS first_checkout_at,
               ra.last_checkout_at AS last_checkout_at,
               ra.last_returned_at AS last_returned_at, {coalesced}
        FROM customers cu
        LEFT JOIN rental_agg ra ON ra.customer_id = cu.id
        LEFT JOIN charge_agg ca ON ca.customer_id = cu.id
        LEFT JOIN payment_agg pa ON pa.customer_id = cu.id
        WHERE cu.created_at <= ? ORDER BY cu.code
        """,  # noqa: S608 - kind names are fixed literals above
        (as_of_text,) * 3
        + (trailing_text, as_of_text, trailing_text, prior_text, trailing_text)
        + (as_of_text,) * 4,
    )
    merge_owed_extra(store, rows, as_of_text)
    return rows
