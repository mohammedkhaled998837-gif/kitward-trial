"""Cohort loading for the customer damage trend report."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def cohort(store: Store, starts: datetime, ends: datetime) -> list[dict[str, Any]]:
    """Returned rentals with first line, damage charges and claims.

    Four set-based queries joined on the cohort window; nothing is
    fetched per rental.
    """
    window = (format_instant(starts), format_instant(ends))
    rentals = store.fetch_all(
        "SELECT r.id, r.returned_at, c.code AS customer_code FROM rentals r "
        "JOIN reservations v ON v.id = r.reservation_id "
        "JOIN customers c ON c.id = v.customer_id "
        "WHERE r.status = 'returned' AND r.returned_at >= ? AND r.returned_at < ? "
        "ORDER BY r.returned_at, r.id",
        window,
    )
    if not rentals:
        return []
    lines = store.fetch_all(
        "SELECT r.id AS rental_id, d.code AS depot_code, g.code AS category_code "
        "FROM rentals r JOIN reservation_lines l ON l.reservation_id = r.reservation_id "
        "JOIN assets a ON a.id = l.asset_id JOIN depots d ON d.id = a.depot_id "
        "JOIN categories g ON g.id = a.category_id "
        "WHERE r.status = 'returned' AND r.returned_at >= ? AND r.returned_at < ? "
        "ORDER BY r.id, d.code, a.code",
        window,
    )
    first_line: dict[int, Any] = {}
    for line in lines:
        first_line.setdefault(int(line["rental_id"]), line)
    charges = store.fetch_all(
        "SELECT ch.rental_id, "
        "SUM(CASE WHEN ch.amount_cents > 0 THEN ch.amount_cents ELSE 0 END) AS gross, "
        "SUM(CASE WHEN ch.amount_cents < 0 THEN -ch.amount_cents ELSE 0 END) AS credits, "
        "COUNT(*) AS n FROM charges ch JOIN rentals r ON r.id = ch.rental_id "
        "WHERE ch.kind = 'damage' AND r.status = 'returned' "
        "AND r.returned_at >= ? AND r.returned_at < ? GROUP BY ch.rental_id",
        window,
    )
    damage = {int(row["rental_id"]): row for row in charges}
    claims = store.fetch_all(
        "SELECT cl.rental_id, COUNT(*) AS n, SUM(cl.claimed_cents) AS claimed, "
        "SUM(COALESCE(cl.assessed_cents, 0)) AS assessed, "
        "SUM(CASE WHEN cl.status = 'settled' THEN 1 ELSE 0 END) AS settled, "
        "SUM(CASE WHEN cl.status = 'settled' THEN COALESCE(cl.assessed_cents, 0) "
        "ELSE 0 END) AS recovery FROM claims cl JOIN rentals r ON r.id = cl.rental_id "
        "WHERE r.status = 'returned' AND r.returned_at >= ? AND r.returned_at < ? "
        "GROUP BY cl.rental_id",
        window,
    )
    claim_by_rental = {int(row["rental_id"]): row for row in claims}
    entries: list[dict[str, Any]] = []
    for row in rentals:
        rental_id = int(row["id"])
        first = first_line.get(rental_id)
        charge = damage.get(rental_id)
        claim = claim_by_rental.get(rental_id)
        gross = int(charge["gross"]) if charge else 0
        entries.append(
            dict(
                rental_id=rental_id,
                customer_code=str(row["customer_code"]),
                returned_at=parse_instant(str(row["returned_at"]), field="returned_at"),
                depot_code=str(first["depot_code"]) if first else None,
                category_code=str(first["category_code"]) if first else None,
                damaged=gross > 0,
                gross_cents=gross,
                credits_cents=int(charge["credits"]) if charge else 0,
                charge_count=int(charge["n"]) if charge else 0,
                claims=int(claim["n"]) if claim else 0,
                claimed_cents=int(claim["claimed"]) if claim else 0,
                assessed_cents=int(claim["assessed"]) if claim else 0,
                settled_claims=int(claim["settled"]) if claim else 0,
                recovery_cents=int(claim["recovery"]) if claim else 0,
            )
        )
    return entries
