"""Customer lifetime trend cohort loading: event aggregates, snapshots."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.store import Store

FIELDS = (
    "gross_cents",
    "credits_cents",
    "net_cents",
    "charge_count",
    "payments_cents",
    "ordinary_refunds_cents",
    "writeoff_cents",
    "deposit_payments_cents",
    "deposit_refunds_cents",
    "checkout_count",
)


def events(store: Store, start_text: str, end_text: str) -> dict[tuple[int, str], dict[str, Any]]:
    """Opening/monthly event aggregates per customer, one set-based query.

    Charges, payments and checkouts union into one stream bucketed
    ``opening`` before the window, else by ``YYYY-MM``. Charges count
    only on rentals checked out before the window ends, matching the
    lifetime report's judged-at rule; every event is cut at the end.
    """
    rows = store.fetch_all(
        """
        SELECT customer_id, bucket,
               SUM(gross_cents) AS gross_cents, SUM(credits_cents) AS credits_cents,
               SUM(net_cents) AS net_cents, SUM(charge_count) AS charge_count,
               SUM(payments_cents) AS payments_cents,
               SUM(ordinary_refunds_cents) AS ordinary_refunds_cents,
               SUM(writeoff_cents) AS writeoff_cents,
               SUM(deposit_payments_cents) AS deposit_payments_cents,
               SUM(deposit_refunds_cents) AS deposit_refunds_cents,
               SUM(checkout_count) AS checkout_count,
               MIN(first_checkout_at) AS first_checkout_at
        FROM (
            SELECT res.customer_id AS customer_id,
                   CASE WHEN ch.created_at < ? THEN 'opening'
                        ELSE substr(ch.created_at, 1, 7) END AS bucket,
                   CASE WHEN ch.amount_cents > 0 THEN ch.amount_cents ELSE 0 END AS gross_cents,
                   CASE WHEN ch.amount_cents < 0 THEN -ch.amount_cents ELSE 0 END AS credits_cents,
                   ch.amount_cents AS net_cents, 1 AS charge_count,
                   0 AS payments_cents, 0 AS ordinary_refunds_cents, 0 AS writeoff_cents,
                   0 AS deposit_payments_cents, 0 AS deposit_refunds_cents,
                   0 AS checkout_count, NULL AS first_checkout_at
            FROM charges ch
            JOIN rentals rt ON rt.id = ch.rental_id
            JOIN reservations res ON res.id = rt.reservation_id
            WHERE rt.checked_out_at < ? AND ch.created_at < ?
            UNION ALL
            SELECT customer_id,
                   CASE WHEN created_at < ? THEN 'opening'
                        ELSE substr(created_at, 1, 7) END,
                   0, 0, 0, 0,
                   CASE WHEN kind = 'payment' THEN amount_cents ELSE 0 END,
                   CASE WHEN kind = 'refund' AND lower(note) NOT LIKE 'deposit refund%'
                        THEN amount_cents ELSE 0 END,
                   CASE WHEN kind = 'writeoff' THEN amount_cents ELSE 0 END,
                   CASE WHEN kind = 'deposit' THEN amount_cents ELSE 0 END,
                   CASE WHEN kind = 'refund' AND lower(note) LIKE 'deposit refund%'
                        THEN amount_cents ELSE 0 END,
                   0, NULL
            FROM payments WHERE created_at < ?
            UNION ALL
            SELECT res.customer_id,
                   CASE WHEN rt.checked_out_at < ? THEN 'opening'
                        ELSE substr(rt.checked_out_at, 1, 7) END,
                   0, 0, 0, 0, 0, 0, 0, 0, 0, 1, rt.checked_out_at
            FROM rentals rt JOIN reservations res ON res.id = rt.reservation_id
            WHERE rt.checked_out_at < ?
        )
        GROUP BY customer_id, bucket
        """,
        (start_text, end_text, end_text, start_text, end_text, start_text, end_text),
    )
    return {(int(row["customer_id"]), str(row["bucket"])): row for row in rows}


def field(row: Mapping[str, Any] | None, name: str) -> int:
    return 0 if row is None else int(row[name])


def snapshot(cumulative: Mapping[str, int]) -> dict[str, int]:
    """Cumulative value, cash, balance and custody at one point."""
    cash = cumulative["payments_cents"] - cumulative["ordinary_refunds_cents"]
    return {
        "historical_value_cents": cumulative["net_cents"],
        "gross_cents": cumulative["gross_cents"],
        "cash_collected_cents": cash,
        "writeoff_cents": cumulative["writeoff_cents"],
        "balance_cents": cumulative["net_cents"] - cash - cumulative["writeoff_cents"],
        "deposit_cash_custody_cents": (
            cumulative["deposit_payments_cents"] - cumulative["deposit_refunds_cents"]
        ),
        "rental_count": cumulative["checkout_count"],
    }
