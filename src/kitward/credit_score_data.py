"""Data loading for customer credit scores.

Split from kitward.customer_credit_score at the loading seam:
obligations, settlements and deposit refunds as of an instant.
"""

from __future__ import annotations

from typing import Any

from kitward.ledger_rows import account_sales_by_customer, stamp_tax_by_rental
from kitward.store import Store


def _obligations(store: Store, as_of_text: str) -> list[dict[str, Any]]:
    """Net charges per rental checked out by ``as_of``, oldest due first."""
    rows = store.fetch_all(
        "SELECT res.customer_id AS customer_id, rt.id AS rental_id, rt.due_at, "
        "rt.checked_out_at, rt.deposit_held_cents, COALESCE(SUM(CASE WHEN "
        "ch.created_at <= ? THEN ch.amount_cents END), 0) AS charges_cents "
        "FROM rentals rt JOIN reservations res ON res.id = rt.reservation_id "
        "LEFT JOIN charges ch ON ch.rental_id = rt.id WHERE rt.checked_out_at <= ? "
        "GROUP BY res.customer_id, rt.id ORDER BY res.customer_id, rt.due_at, rt.id",
        (as_of_text, as_of_text),
    )
    stamp_tax_by_rental(store, rows, as_of_text)
    account = account_sales_by_customer(store, as_of_text)
    # Account sales ride on the customer's first obligation row; a
    # customer with none gets a synthetic row carrying them alone.
    for row in rows:
        row["account_sales_cents"] = account.pop(int(row["customer_id"]), 0)
    for cid, amount in account.items():
        if amount:
            rows.append(
                dict.fromkeys(("rental_id", "deposit_held_cents", "charges_cents", "tax_cents"), 0)
                | {
                    "customer_id": cid,
                    "due_at": as_of_text,
                    "checked_out_at": as_of_text,
                    "account_sales_cents": amount,
                }
            )
    return rows


def _settlements(store: Store, as_of_text: str) -> list[dict[str, Any]]:
    """Signed settlements at or before ``as_of``; custody excluded."""
    return store.fetch_all(
        "SELECT customer_id, rental_id, kind, created_at, CASE WHEN kind = 'refund' "
        "THEN -amount_cents ELSE amount_cents END AS signed_cents FROM payments "
        "WHERE created_at <= ? AND (kind IN ('payment', 'writeoff') OR (kind = 'refund' "
        "AND lower(note) NOT LIKE 'deposit refund%')) "
        "ORDER BY customer_id, created_at, id",
        (as_of_text,),
    )


def _deposit_refunds(store: Store, as_of_text: str) -> dict[int, int]:
    rows = store.fetch_all(
        "SELECT customer_id, SUM(amount_cents) AS total FROM payments "
        "WHERE created_at <= ? AND kind = 'refund' "
        "AND lower(note) LIKE 'deposit refund%' GROUP BY customer_id",
        (as_of_text,),
    )
    return {int(row["customer_id"]): int(row["total"]) for row in rows}
