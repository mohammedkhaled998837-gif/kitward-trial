"""Profit waterfall loading: maintenance, write-offs, memo, counts.

The set-based reads behind :mod:`kitward.profit_waterfall` for one
half-open window: done maintenance cost by depot and month with the
committed-but-not-yet-cost memo beside it, write-off totals with
their monthly split, the memo figures that never enter profit
(procurement ordered, cash collected), and the positive/negative
charge counts. Recognition rules live in the report module's
docstring; these helpers only fetch and bucket.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store

# Purchase-order statuses that commit spend; drafts and cancellations
# do not. Mirrors the budget report's recognition rule.
COMMITTED_ORDER_STATUSES = ("placed", "partially_received", "received")
# Maintenance statuses booked but not yet a cost.
COMMITTED_MAINTENANCE_STATUSES = ("scheduled", "in_progress")


def maintenance(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[str, int], dict[str, int], int, int, int]:
    """Done cost by depot and month, counts, and committed memo cost."""
    rows = store.fetch_all(
        """
        SELECT d.code AS depot_code, substr(mo.starts_at, 1, 7) AS month,
               mo.status AS status, SUM(mo.cost_cents) AS cost_cents,
               COUNT(*) AS order_count
        FROM maintenance_orders mo
        JOIN assets a ON a.id = mo.asset_id
        JOIN depots d ON d.id = a.depot_id
        WHERE mo.starts_at >= ? AND mo.starts_at < ?
          AND mo.status IN ('done', 'scheduled', 'in_progress')
        GROUP BY d.code, month, mo.status
        """,
        (start_text, end_text),
    )
    by_depot: dict[str, int] = {}
    by_month: dict[str, int] = {}
    done_count = 0
    committed_cents = 0
    committed_count = 0
    for row in rows:
        cost = int(row["cost_cents"])
        count = int(row["order_count"])
        if row["status"] == "done":
            by_depot[str(row["depot_code"])] = by_depot.get(str(row["depot_code"]), 0) + cost
            by_month[str(row["month"])] = by_month.get(str(row["month"]), 0) + cost
            done_count += count
        else:
            committed_cents += cost
            committed_count += count
    return by_depot, by_month, done_count, committed_cents, committed_count


def writeoffs(store: Store, start_text: str, end_text: str) -> tuple[int, int, dict[str, int]]:
    """Write-off total, count and monthly split for the window."""
    rows = store.fetch_all(
        """
        SELECT substr(created_at, 1, 7) AS month,
               SUM(amount_cents) AS total_cents, COUNT(*) AS writeoff_count
        FROM payments
        WHERE kind = 'writeoff' AND created_at >= ? AND created_at < ?
        GROUP BY month
        """,
        (start_text, end_text),
    )
    by_month = {str(row["month"]): int(row["total_cents"]) for row in rows}
    return (
        sum(by_month.values()),
        sum(int(row["writeoff_count"]) for row in rows),
        by_month,
    )


def memo(store: Store, start_text: str, end_text: str) -> dict[str, Any]:
    """Figures beside the waterfall, never subtracted from profit."""
    procurement = store.fetch_one(
        """
        SELECT COALESCE(SUM(line.quantity * line.unit_cost_cents), 0) AS ordered_cents,
               COUNT(DISTINCT po.id) AS order_count
        FROM purchase_orders po
        JOIN purchase_order_lines line ON line.po_id = po.id
        WHERE po.status IN (?, ?, ?) AND po.ordered_at >= ? AND po.ordered_at < ?
        """,
        (*COMMITTED_ORDER_STATUSES, start_text, end_text),
    )
    cash = store.fetch_one(
        """
        SELECT COALESCE(SUM(CASE
                   WHEN kind = 'payment' THEN amount_cents
                   WHEN kind = 'refund'
                        AND lower(note) NOT LIKE 'deposit refund%'
                       THEN -amount_cents
                   ELSE 0 END), 0) AS net_cash_cents,
               COALESCE(SUM(CASE WHEN kind = 'payment'
                                 THEN amount_cents ELSE 0 END), 0) AS payments_cents,
               COALESCE(SUM(CASE
                   WHEN kind = 'refund'
                        AND lower(note) NOT LIKE 'deposit refund%'
                       THEN amount_cents ELSE 0 END), 0) AS refunds_cents
        FROM payments
        WHERE created_at >= ? AND created_at < ?
        """,
        (start_text, end_text),
    )
    return {
        "procurement_ordered_cents": int(procurement["ordered_cents"]) if procurement else 0,
        "procurement_order_count": int(procurement["order_count"]) if procurement else 0,
        "cash_payments_cents": int(cash["payments_cents"]) if cash else 0,
        "cash_refunds_cents": int(cash["refunds_cents"]) if cash else 0,
        "net_cash_collected_cents": int(cash["net_cash_cents"]) if cash else 0,
    }


def charge_counts(store: Store, start_text: str, end_text: str) -> tuple[int, int]:
    """Positive and negative charge counts for the window."""
    row = store.fetch_one(
        """
        SELECT COALESCE(SUM(CASE WHEN amount_cents > 0 THEN 1 ELSE 0 END), 0)
                   AS gross_count,
               COALESCE(SUM(CASE WHEN amount_cents < 0 THEN 1 ELSE 0 END), 0)
                   AS credit_count
        FROM charges
        WHERE created_at >= ? AND created_at < ?
        """,
        (start_text, end_text),
    )
    if row is None:
        return 0, 0
    return int(row["gross_count"]), int(row["credit_count"])
