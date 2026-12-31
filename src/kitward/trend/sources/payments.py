"""The one payment reader every trend metric shares.

Settlements in the half-open window with the customer, rental and
reservation they belong to and the rental's lines in house split
order (depot code, then asset code). A payment with no rental
carries ``rental_id``/``reservation_id`` as ``None`` and no lines;
scopes read that as unattributed, never guessed.
"""

from __future__ import annotations

from dataclasses import dataclass

from kitward.store import Store
from kitward.trend.sources.charges import ChargeLine


@dataclass(frozen=True)
class PaymentRow:
    """One window payment with the rental lines it belongs to."""

    customer_id: int
    rental_id: int | None
    reservation_id: int | None
    kind: str
    amount_cents: int
    method: str
    note: str
    month: str
    lines: tuple[ChargeLine, ...]


def read_payments(store: Store, start_text: str, end_text: str) -> list[PaymentRow]:
    """Every payment in ``[start, end)``, id order, with its lines."""
    lines_by_reservation: dict[int, list[ChargeLine]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, a.category_id, a.depot_id,
               a.status, d.code AS depot_code, c.code AS category_code
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE rl.reservation_id IN (SELECT rt.reservation_id FROM rentals rt
            JOIN payments p ON p.rental_id = rt.id
            WHERE p.created_at >= ? AND p.created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        line = ChargeLine(
            asset_id=int(row["asset_id"]),
            category_id=int(row["category_id"]),
            depot_id=int(row["depot_id"]),
            depot_code=str(row["depot_code"]),
            category_code=str(row["category_code"]),
            status=str(row["status"]),
        )
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(line)
    payments = []
    for row in store.fetch_all(
        """
        SELECT p.customer_id, p.rental_id, rt.reservation_id, p.kind,
               p.amount_cents, p.method, p.note,
               substr(p.created_at, 1, 7) AS month
        FROM payments p LEFT JOIN rentals rt ON rt.id = p.rental_id
        WHERE p.created_at >= ? AND p.created_at < ? ORDER BY p.id
        """,
        (start_text, end_text),
    ):
        reservation_id = row["reservation_id"]
        payments.append(
            PaymentRow(
                customer_id=int(row["customer_id"]),
                rental_id=None if row["rental_id"] is None else int(row["rental_id"]),
                reservation_id=None if reservation_id is None else int(reservation_id),
                kind=str(row["kind"]),
                amount_cents=int(row["amount_cents"]),
                method=str(row["method"]),
                note=str(row["note"]),
                month=str(row["month"]),
                lines=tuple(
                    lines_by_reservation.get(int(reservation_id), ())
                    if reservation_id is not None
                    else ()
                ),
            )
        )
    return payments
