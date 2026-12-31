"""The one charge reader every trend metric shares.

Every charge in the half-open window with its rental's lines, in
the order shares have always split: lines by depot code then
asset code, so the sign-carrying remainder cent lands on the
first line. A charge whose rental has no lines carries an empty
tuple; every scope reads that as unattributed, never guessed.
"""

from __future__ import annotations

from dataclasses import dataclass

from kitward.store import Store


@dataclass(frozen=True)
class ChargeLine:
    """One rental line a charge splits across, in house split order."""

    asset_id: int
    category_id: int
    depot_id: int
    depot_code: str
    category_code: str
    status: str


@dataclass(frozen=True)
class ChargeRow:
    """One window charge with the rental lines it belongs to."""

    rental_id: int
    reservation_id: int
    customer_id: int
    kind: str
    amount_cents: int
    month: str
    lines: tuple[ChargeLine, ...]


def read_charges(store: Store, start_text: str, end_text: str) -> list[ChargeRow]:
    """Every charge in ``[start, end)`` with its rental's lines.

    Two set-based queries: the charges in id order, and their
    rentals' lines ordered depot code then asset code.
    """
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
            JOIN charges ch ON ch.rental_id = rt.id
            WHERE ch.created_at >= ? AND ch.created_at < ?)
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
    charges = []
    for row in store.fetch_all(
        """
        SELECT ch.rental_id, rt.reservation_id, rv.customer_id, ch.kind,
               ch.amount_cents, substr(ch.created_at, 1, 7) AS month
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations rv ON rv.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ? ORDER BY ch.id
        """,
        (start_text, end_text),
    ):
        reservation_id = int(row["reservation_id"])
        charges.append(
            ChargeRow(
                rental_id=int(row["rental_id"]),
                reservation_id=reservation_id,
                customer_id=int(row["customer_id"]),
                kind=str(row["kind"]),
                amount_cents=int(row["amount_cents"]),
                month=str(row["month"]),
                lines=tuple(lines_by_reservation.get(reservation_id, ())),
            )
        )
    return charges
