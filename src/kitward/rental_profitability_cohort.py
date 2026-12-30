"""Cohort loading for per-rental profitability.

The two set-based reads behind
:func:`kitward.rental_profitability.rental_profitability_report`:
cohort rentals with charge, settlement and inspection aggregates
from grouped subqueries (no fan-out), and their reservation lines
keyed by rental id. A rental belongs to the half-open window in
which it was checked out; passing a rental id beside an empty
window selects exactly that rental, whatever its checkout instant.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store

CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")


def cohort_rows(
    store: Store, start_text: str, end_text: str, rental_id: int | None = None
) -> list[dict[str, Any]]:
    """Cohort rentals with aggregates from grouped subqueries (no fan-out)."""
    kind_columns = ",\n               ".join(
        f"COALESCE(ch.{kind}_cents, 0) AS {kind}_cents" for kind in CHARGE_KINDS
    )
    kind_sums = ",\n                   ".join(
        f"SUM(CASE WHEN kind = '{kind}' THEN amount_cents ELSE 0 END) AS {kind}_cents"
        for kind in CHARGE_KINDS
    )
    return store.fetch_all(
        f"""
        SELECT rt.id AS rental_id, rt.reservation_id, rt.checked_out_at,
               rt.due_at, rt.returned_at, rt.status, rt.deposit_held_cents,
               cu.code AS customer_code, cu.name AS customer_name,
               COALESCE(ch.charge_count, 0) AS charge_count,
               COALESCE(ch.gross_cents, 0) AS gross_cents,
               COALESCE(ch.credits_cents, 0) AS credits_cents,
               COALESCE(ch.net_cents, 0) AS net_cents, {kind_columns},
               COALESCE(pay.cash_cents, 0) AS cash_cents,
               COALESCE(pay.refunds_cents, 0) AS refunds_cents,
               COALESCE(pay.writeoff_cents, 0) AS writeoff_cents,
               COALESCE(pay.deposit_refunded_cents, 0) AS deposit_refunded_cents,
               COALESCE(insp.damage_cents, 0) AS inspection_damage_cents,
               COALESCE(insp.inspection_count, 0) AS inspection_count
        FROM rentals rt
        JOIN reservations res ON res.id = rt.reservation_id
        JOIN customers cu ON cu.id = res.customer_id
        LEFT JOIN (
            SELECT rental_id, COUNT(*) AS charge_count,
                   SUM(CASE WHEN amount_cents > 0 THEN amount_cents ELSE 0 END) AS gross_cents,
                   SUM(CASE WHEN amount_cents < 0 THEN -amount_cents ELSE 0 END) AS credits_cents,
                   SUM(amount_cents) AS net_cents, {kind_sums}
            FROM charges GROUP BY rental_id
        ) ch ON ch.rental_id = rt.id
        LEFT JOIN (
            SELECT rental_id,
                   SUM(CASE WHEN kind = 'payment' THEN amount_cents ELSE 0 END) AS cash_cents,
                   SUM(CASE WHEN kind = 'refund' AND lower(note) NOT LIKE 'deposit refund%'
                            THEN amount_cents ELSE 0 END) AS refunds_cents,
                   SUM(CASE WHEN kind = 'writeoff' THEN amount_cents ELSE 0 END) AS writeoff_cents,
                   SUM(CASE WHEN kind = 'refund' AND lower(note) LIKE 'deposit refund%'
                            THEN amount_cents ELSE 0 END) AS deposit_refunded_cents
            FROM payments WHERE rental_id IS NOT NULL GROUP BY rental_id
        ) pay ON pay.rental_id = rt.id
        LEFT JOIN (
            SELECT rental_id, COUNT(*) AS inspection_count,
                   SUM(damage_cents) AS damage_cents
            FROM inspections WHERE rental_id IS NOT NULL GROUP BY rental_id
        ) insp ON insp.rental_id = rt.id
        WHERE rt.checked_out_at >= ? AND rt.checked_out_at < ?
           OR rt.id = ?
        ORDER BY rt.id
        """,  # noqa: S608 - kind names are fixed literals above
        (start_text, end_text, rental_id),
    )


def line_rows(
    store: Store, start_text: str, end_text: str, rental_id: int | None = None
) -> dict[int, list[dict[str, Any]]]:
    """Reservation lines for the cohort, keyed by rental id."""
    rows = store.fetch_all(
        """
        SELECT rt.id AS rental_id, a.code AS asset_code,
               a.replacement_cents AS replacement_cents,
               d.code AS depot_code, c.code AS category_code,
               rl.daily_rate_cents AS daily_rate_cents,
               rl.deposit_cents AS line_deposit_cents
        FROM rentals rt
        JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE rt.checked_out_at >= ? AND rt.checked_out_at < ?
           OR rt.id = ?
        ORDER BY rt.id, a.code
        """,
        (start_text, end_text, rental_id),
    )
    by_rental: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_rental.setdefault(int(row["rental_id"]), []).append(row)
    return by_rental
