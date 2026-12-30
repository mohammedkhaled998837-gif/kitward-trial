"""Cohort loading for the customer deposit trend report.

Opening custody, monthly custody flow in scope, deposit stock at the window
end, and out-of-scope reconciliation, loaded set-based from custody payment
rows (``deposit`` taken, marker ``refund`` handed back) and held rentals.
"""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import aggregate_setup, finish_seen_counts, scoped_blank_month_fn
from kitward.store import Store

SUM_KEYS = (
    "taken_cents",
    "refunded_cents",
    "net_flow_cents",
    "taken_count",
    "refund_count",
    "custody_event_count",
)
STOCK_KEYS = (
    "held_rental_count",
    "awaiting_refund_count",
    "awaiting_refund_cents",
    "still_out_count",
    "still_out_cents",
    "over_refunded_count",
)


blank_month = scoped_blank_month_fn(SUM_KEYS, ("rental_count",))


def add(month: dict[str, Any], taken: bool, amount: int) -> None:
    month["taken_cents" if taken else "refunded_cents"] += amount
    month["net_flow_cents"] += amount if taken else -amount
    month["taken_count" if taken else "refund_count"] += 1
    month["custody_event_count"] += 1


def lines(store: Store, end_text: str) -> dict[int, list[tuple[int, str, str]]]:
    """Reservation lines ordered depot then asset, for scoped rentals."""
    by_reservation: dict[int, list[tuple[int, str, str]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, d.code AS depot_code, c.code AS category_code
        FROM reservation_lines rl JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id JOIN categories c ON c.id = a.category_id
        WHERE rl.reservation_id IN (
            SELECT rt.reservation_id FROM rentals rt WHERE rt.id IN (
                SELECT p.rental_id FROM payments p WHERE p.created_at < ?
                  AND (p.kind = 'deposit' OR (p.kind = 'refund'
                       AND lower(p.note) LIKE 'deposit refund%')))
            UNION SELECT rt.reservation_id FROM rentals rt
            WHERE rt.checked_out_at < ? AND rt.deposit_held_cents > 0)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (end_text, end_text),
    ):
        by_reservation.setdefault(int(row["reservation_id"]), []).append(
            (int(row["asset_id"]), str(row["depot_code"]), str(row["category_code"]))
        )
    return by_reservation


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    category: str | None,
) -> dict[str, Any]:
    """Opening custody, monthly flow in scope, stock, reconciliation."""

    def in_scope(reservation_lines: list[tuple[int, str, str]]) -> bool:
        return (
            depot is None or (bool(reservation_lines) and reservation_lines[0][1] == depot)
        ) and (
            category is None or (bool(reservation_lines) and reservation_lines[0][2] == category)
        )

    blank, monthly, scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    lines_by_reservation = lines(store, end_text)
    opening: dict[int, int] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}
    refunded_by_rental: dict[int, int] = {}
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    opening_outside = opening_all = 0
    rows = store.fetch_all(
        """
        SELECT p.customer_id, p.rental_id, rt.reservation_id, p.kind, p.amount_cents,
               p.created_at, substr(p.created_at, 1, 7) AS month
        FROM payments p LEFT JOIN rentals rt ON rt.id = p.rental_id
        WHERE p.created_at < ? AND (p.kind = 'deposit' OR (p.kind = 'refund'
               AND lower(p.note) LIKE 'deposit refund%')) ORDER BY p.id
        """,
        (end_text,),
    )
    for row in rows:
        taken = str(row["kind"]) == "deposit"
        amount = int(row["amount_cents"])
        rental_id = row["rental_id"]
        if not taken and rental_id is not None:
            refunded_by_rental[int(rental_id)] = refunded_by_rental.get(int(rental_id), 0) + amount
        reservation_lines = (
            lines_by_reservation.get(int(row["reservation_id"]), [])
            if rental_id is not None
            else []
        )
        scoped = in_scope(reservation_lines)
        if str(row["created_at"]) < start_text:
            signed = amount if taken else -amount
            opening_all += signed
            if scoped:
                customer_id = int(row["customer_id"])
                opening[customer_id] = opening.get(customer_id, 0) + signed
            else:
                opening_outside += signed
            continue
        month = str(row["month"])
        add(window, taken, amount)
        if not scoped:
            add(outside, taken, amount)
            continue
        customer_id = int(row["customer_id"])
        cell = monthly.setdefault((customer_id, month), blank_month(blank[month]))
        add(cell, taken, amount)
        if rental_id is not None:
            rentals_seen.setdefault((customer_id, month), set()).add(int(rental_id))
            customer_rentals.setdefault(customer_id, set()).add(int(rental_id))
            scope_rentals_by_month[month].add(int(rental_id))
    finish_seen_counts(monthly, {"rental_count": rentals_seen})
    stock: dict[int, dict[str, Any]] = {}
    for row in store.fetch_all(
        """
        SELECT rt.id, rt.reservation_id, rt.returned_at, rt.deposit_held_cents, r.customer_id
        FROM rentals rt JOIN reservations r ON r.id = rt.reservation_id
        WHERE rt.checked_out_at < ? AND rt.deposit_held_cents > 0 ORDER BY rt.id
        """,
        (end_text,),
    ):
        reservation_lines = lines_by_reservation.get(int(row["reservation_id"]), [])
        if not in_scope(reservation_lines):
            continue
        remaining = int(row["deposit_held_cents"]) - refunded_by_rental.get(int(row["id"]), 0)
        entry = stock.setdefault(
            int(row["customer_id"]),
            {**dict.fromkeys(STOCK_KEYS, 0), "oldest_awaiting_returned_at": None},
        )
        entry["held_rental_count"] += 1
        if remaining == 0:
            continue
        if remaining < 0:
            entry["over_refunded_count"] += 1
        returned = row["returned_at"]
        if returned is not None and str(returned) < end_text:
            entry["awaiting_refund_count"] += 1
            entry["awaiting_refund_cents"] += remaining
            oldest = entry["oldest_awaiting_returned_at"]
            if oldest is None or str(returned) < str(oldest):
                entry["oldest_awaiting_returned_at"] = str(returned)
        else:
            entry["still_out_count"] += 1
            entry["still_out_cents"] += remaining
    return dict(
        monthly=monthly,
        opening=opening,
        customer_rentals=customer_rentals,
        scope_rentals_by_month=scope_rentals_by_month,
        outside=outside,
        window=window,
        opening_outside=opening_outside,
        opening_all=opening_all,
        stock=stock,
    )
