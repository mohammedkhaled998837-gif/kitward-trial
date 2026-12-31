"""Customer concentration exposure loading: settlement balances,
deposit custody and forward pipeline per customer at the window end.

Three set-based queries, each keyed by customer code. Balances
follow the ledger settlement definition (payments and write-offs
settle, ordinary refunds un-settle, deposits and deposit refunds
are custody and never settlement); custody floors each rental at
zero and counts over-refunded rentals beside; pipeline is quoted
cents on confirmed reservations starting at or after the end.
"""

from __future__ import annotations

from kitward.ledger_rows import owed_extra_by_customer
from kitward.store import Store


def balances(store: Store, end_text: str) -> dict[str, int]:
    """Settlement balance per customer code from records before end."""
    rows = store.fetch_all(
        "SELECT cu.id AS id, cu.code AS code, "
        "COALESCE((SELECT SUM(ch.amount_cents) FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations res ON res.id = rt.reservation_id "
        "WHERE res.customer_id = cu.id AND ch.created_at < ?), 0) "
        "+ COALESCE((SELECT SUM(CASE "
        "WHEN p.kind = 'refund' AND lower(p.note) LIKE 'deposit refund%' THEN 0 "
        "WHEN p.kind = 'refund' THEN p.amount_cents "
        "ELSE -p.amount_cents END) FROM payments p "
        "WHERE p.customer_id = cu.id AND p.created_at < ? "
        "AND p.kind IN ('payment', 'writeoff', 'refund')), 0) AS balance "
        "FROM customers cu",
        (end_text, end_text),
    )
    extra = owed_extra_by_customer(store, end_text, before=True)
    return {str(row["code"]): int(row["balance"]) + extra.get(int(row["id"]), 0) for row in rows}


def custody(store: Store, end_text: str) -> tuple[dict[str, int], int]:
    """Deposit custody per customer code, plus over-refunded count."""
    rows = store.fetch_all(
        "SELECT cu.code AS code, rt.deposit_held_cents AS held, "
        "COALESCE((SELECT SUM(p.amount_cents) FROM payments p "
        "WHERE p.rental_id = rt.id AND p.kind = 'refund' "
        "AND lower(p.note) LIKE 'deposit refund%' AND p.created_at < ?), 0) "
        "AS refunded "
        "FROM rentals rt "
        "JOIN reservations res ON res.id = rt.reservation_id "
        "JOIN customers cu ON cu.id = res.customer_id "
        "WHERE rt.checked_out_at < ? AND rt.deposit_held_cents > 0",
        (end_text, end_text),
    )
    held_by_code: dict[str, int] = {}
    over_refunded = 0
    for row in rows:
        remaining = int(row["held"]) - int(row["refunded"])
        if remaining < 0:
            over_refunded += 1
            remaining = 0
        code = str(row["code"])
        held_by_code[code] = held_by_code.get(code, 0) + remaining
    return held_by_code, over_refunded


def pipeline(store: Store, end_text: str) -> dict[str, tuple[int, int]]:
    """Confirmed future quoted cents and count per customer code."""
    rows = store.fetch_all(
        "SELECT cu.code AS code, COALESCE(SUM(res.quoted_cents), 0) AS quoted, "
        "COUNT(res.id) AS bookings "
        "FROM customers cu "
        "LEFT JOIN reservations res ON res.customer_id = cu.id "
        "AND res.status = 'confirmed' AND res.starts_at >= ? "
        "GROUP BY cu.id, cu.code",
        (end_text,),
    )
    return {str(row["code"]): (int(row["quoted"]), int(row["bookings"])) for row in rows}
