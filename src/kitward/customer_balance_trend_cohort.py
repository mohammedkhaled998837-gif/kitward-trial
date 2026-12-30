"""Cohort loading for the customer balance trend report.

Opening balances, monthly balance movements and excluded deposit
custody, read set-based from charges and payments before the window
end; movements follow the ledger balance exactly and deposit custody
is totalled beside the window, never in the balance.
"""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import aggregate_setup, finish_seen_counts, scoped_blank_month_fn
from kitward.store import Store

SUM_KEYS = (
    "charged_cents",
    "payments_cents",
    "writeoffs_cents",
    "refunds_cents",
    "net_movement_cents",
    "charge_count",
    "payment_count",
    "writeoff_count",
    "refund_count",
    "movement_count",
)
EXCLUDED_KEYS = (
    "excluded_deposit_cents",
    "excluded_deposit_count",
    "excluded_deposit_refund_cents",
    "excluded_deposit_refund_count",
)


blank_month = scoped_blank_month_fn(SUM_KEYS)


def add(month: dict[str, Any], kind: str, amount: int) -> None:
    """One signed balance movement: charge/refund add, payment/writeoff subtract."""
    if kind == "charge":
        month["charged_cents"] += amount
        month["net_movement_cents"] += amount
        month["charge_count"] += 1
    elif kind == "payment":
        month["payments_cents"] += amount
        month["net_movement_cents"] -= amount
        month["payment_count"] += 1
    elif kind == "writeoff":
        month["writeoffs_cents"] += amount
        month["net_movement_cents"] -= amount
        month["writeoff_count"] += 1
    else:  # ordinary refund
        month["refunds_cents"] += amount
        month["net_movement_cents"] += amount
        month["refund_count"] += 1
    month["movement_count"] += 1


def aggregates(
    store: Store, start_text: str, end_text: str, segments: list[dict[str, Any]]
) -> dict[str, Any]:
    """Opening balances, monthly movements, excluded custody, window totals."""
    blank, monthly, scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    opening: dict[int, int] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}
    window = dict.fromkeys(SUM_KEYS, 0)
    excluded = dict.fromkeys(EXCLUDED_KEYS, 0)
    opening_all = 0

    def record(customer_id: int, rental_id: int | None, kind: str, amount: int, at: str) -> None:
        nonlocal opening_all
        signed = amount if kind in ("charge", "refund") else -amount
        if at < start_text:
            opening_all += signed
            opening[customer_id] = opening.get(customer_id, 0) + signed
            return
        month = at[:7]
        add(window, kind, amount)
        cell = monthly.setdefault((customer_id, month), blank_month(blank[month]))
        add(cell, kind, amount)
        if rental_id is not None:
            rentals_seen.setdefault((customer_id, month), set()).add(rental_id)
            customer_rentals.setdefault(customer_id, set()).add(rental_id)
            scope_rentals_by_month[month].add(rental_id)

    for row in store.fetch_all(
        """
        SELECT r.customer_id, ch.rental_id, ch.amount_cents, ch.created_at
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations r ON r.id = rt.reservation_id
        WHERE ch.created_at < ? ORDER BY ch.id
        """,
        (end_text,),
    ):
        record(
            int(row["customer_id"]),
            int(row["rental_id"]),
            "charge",
            int(row["amount_cents"]),
            str(row["created_at"]),
        )
    for row in store.fetch_all(
        """
        SELECT customer_id, rental_id, kind, note, amount_cents, created_at
        FROM payments WHERE created_at < ? ORDER BY id
        """,
        (end_text,),
    ):
        kind = str(row["kind"])
        amount = int(row["amount_cents"])
        at = str(row["created_at"])
        deposit_refund = kind == "refund" and str(row["note"]).lower().startswith("deposit refund")
        if kind == "deposit" or deposit_refund:
            if start_text <= at:  # custody beside the window, never in the balance
                prefix = "excluded_deposit" if kind == "deposit" else "excluded_deposit_refund"
                excluded[f"{prefix}_cents"] += amount
                excluded[f"{prefix}_count"] += 1
            continue
        rental_id = row["rental_id"]
        record(
            int(row["customer_id"]),
            None if rental_id is None else int(rental_id),
            kind,
            amount,
            at,
        )
    finish_seen_counts(monthly, {"rental_count": rentals_seen})
    return dict(
        monthly=monthly,
        opening=opening,
        customer_rentals=customer_rentals,
        scope_rentals_by_month=scope_rentals_by_month,
        window=window,
        excluded=excluded,
        opening_all=opening_all,
    )
