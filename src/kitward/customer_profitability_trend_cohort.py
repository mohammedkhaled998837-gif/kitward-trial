"""Cohort loading for the customer profitability trend report."""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import scoped_blank_month_fn
from kitward.store import Store

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
SUM_KEYS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_cents",
    "core_cents",
    "friction_cents",
    "other_cents",
    "charge_count",
    "rental_count",
)


blank_month = scoped_blank_month_fn(SUM_KEYS)


def aggregates(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[tuple[int, str], dict[str, Any]], dict[int, int]]:
    """Per-customer monthly aggregates plus distinct rentals per customer.

    Two set-based queries: charges grouped by customer and creation
    month, and distinct rentals carrying a charge in the window (a
    rental billed across two months is one rental, so the monthly
    counts must not simply be summed into the total).
    """
    kind_columns = ",\n               ".join(
        f"COALESCE(SUM(CASE WHEN ch.kind = '{kind}' THEN ch.amount_cents END), 0) AS {kind}_cents"
        for kind in KINDS
    )
    rows = store.fetch_all(
        f"""
        SELECT res.customer_id AS customer_id,
               substr(ch.created_at, 1, 7) AS month,
               COUNT(DISTINCT rt.id) AS rental_count,
               COUNT(ch.id) AS charge_count,
               COALESCE(SUM(CASE WHEN ch.amount_cents > 0
                                 THEN ch.amount_cents END), 0)
                   AS gross_revenue_cents,
               COALESCE(SUM(CASE WHEN ch.amount_cents < 0
                                 THEN -ch.amount_cents END), 0)
                   AS credits_cents,
               COALESCE(SUM(ch.amount_cents), 0) AS net_cents,
               {kind_columns}
        FROM charges ch
        JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations res ON res.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ?
        GROUP BY res.customer_id, month
        """,  # noqa: S608 - kind names are fixed literals above
        (start_text, end_text),
    )
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        monthly[(int(row["customer_id"]), str(row["month"]))] = row
    rental_rows = store.fetch_all(
        """
        SELECT res.customer_id AS customer_id,
               COUNT(DISTINCT rt.id) AS rental_count
        FROM charges ch
        JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations res ON res.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ?
        GROUP BY res.customer_id
        """,
        (start_text, end_text),
    )
    rentals = {int(row["customer_id"]): int(row["rental_count"]) for row in rental_rows}
    return monthly, rentals
