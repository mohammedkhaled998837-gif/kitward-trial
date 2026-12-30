"""Cohort loading for the category deposit trend report.

The set-based queries behind ``category_deposit_trend``: reservation
lines in depot-then-asset order, deposits taken at checkout and
deposit refunds recorded, split evenly across each rental's lines
with the sign-carrying remainder to the first line, per-category
monthly custody shares, and the unattributed / out-of-scope /
window reconciliation beside them.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_revenue_trend_cohort import split as _split
from kitward.depot_deposit_trend import _REFUND_MARKER, _SUM_KEYS, _add_flow, _blank_month
from kitward.scoped_trend_support import finish_nested_seen_counts
from kitward.store import Store

__all__ = ["aggregates"]


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
) -> dict[str, Any]:
    """Per-category monthly custody shares in scope, plus reconciliation:
    three set-based queries (lines, deposits taken, deposit refunds);
    out-of-depot and line-less shares are totalled beside."""
    blank = {str(segment["month"]): segment for segment in segments}
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    seen: dict[tuple[int, str], dict[str, set[int]]] = {}
    category_rentals: dict[int, set[int]] = {}
    category_assets: dict[int, set[int]] = {}
    retired_deposit: set[int] = set()
    scope_rentals_by_month: dict[str, set[int]] = {month: set() for month in blank}
    unattributed = {month: _blank_month(segment) for month, segment in blank.items()}
    stray: dict[str, dict[str, set[int]]] = {m: {"rental": set(), "customer": set()} for m in blank}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)
    window_rentals: set[int] = set()
    lines_by_rental: dict[int, list[tuple[int, int, str, str]]] = {}
    for row in store.fetch_all(
        """
        SELECT rt.id AS rental_id, rl.asset_id, a.category_id, a.status,
               d.code AS depot_code
        FROM rentals rt
        JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        WHERE (rt.checked_out_at >= ? AND rt.checked_out_at < ?
               AND rt.deposit_held_cents > 0)
           OR rt.id IN (SELECT p.rental_id FROM payments p
               WHERE p.kind = 'refund' AND lower(p.note) LIKE ?
                 AND p.created_at >= ? AND p.created_at < ?)
        ORDER BY rt.id, d.code, a.code
        """,
        (start_text, end_text, _REFUND_MARKER, start_text, end_text),
    ):
        lines_by_rental.setdefault(int(row["rental_id"]), []).append(
            (
                int(row["asset_id"]),
                int(row["category_id"]),
                str(row["depot_code"]),
                str(row["status"]),
            )
        )
    flows = [
        (
            "taken",
            store.fetch_all(
                """
                SELECT rt.id AS rental_id, rv.customer_id,
                       rt.deposit_held_cents AS amount_cents,
                       substr(rt.checked_out_at, 1, 7) AS month
                FROM rentals rt
                JOIN reservations rv ON rv.id = rt.reservation_id
                WHERE rt.checked_out_at >= ? AND rt.checked_out_at < ?
                  AND rt.deposit_held_cents > 0 ORDER BY rt.id
                """,
                (start_text, end_text),
            ),
        ),
        (
            "refunded",
            store.fetch_all(
                """
                SELECT p.rental_id, p.customer_id, p.amount_cents,
                       substr(p.created_at, 1, 7) AS month
                FROM payments p
                WHERE p.kind = 'refund' AND lower(p.note) LIKE ?
                  AND p.created_at >= ? AND p.created_at < ? ORDER BY p.id
                """,
                (_REFUND_MARKER, start_text, end_text),
            ),
        ),
    ]
    window_rows = {"taken": 0, "refunded": 0}
    for flow, rows in flows:
        for row in rows:
            month, amount = str(row["month"]), int(row["amount_cents"])
            window_rows[flow] += 1
            _add_flow(window, flow, amount)
            rental_id = row["rental_id"]
            if rental_id is not None:
                window_rentals.add(int(rental_id))
            lines = lines_by_rental.get(int(rental_id), []) if rental_id is not None else []
            if not lines:
                _add_flow(unattributed[month], flow, amount)
                if rental_id is not None:
                    stray[month]["rental"].add(int(rental_id))
                stray[month]["customer"].add(int(row["customer_id"]))
                continue
            share, remainder = _split(amount, len(lines))
            for index, (asset_id, category_id, line_depot, status) in enumerate(lines):
                part = share + (remainder if index == 0 else 0)
                if depot is not None and line_depot != depot:
                    _add_flow(outside, flow, part)
                    continue
                cell = monthly.setdefault((category_id, month), _blank_month(blank[month]))
                _add_flow(cell, flow, part)
                cell_seen = seen.setdefault(
                    (category_id, month), {"rental": set(), "customer": set(), "asset": set()}
                )
                cell_seen["rental"].add(int(rental_id))
                cell_seen["customer"].add(int(row["customer_id"]))
                cell_seen["asset"].add(asset_id)
                category_rentals.setdefault(category_id, set()).add(int(rental_id))
                category_assets.setdefault(category_id, set()).add(asset_id)
                if status in ("retired", "lost"):
                    retired_deposit.add(category_id)
                scope_rentals_by_month[month].add(int(rental_id))
    finish_nested_seen_counts(monthly, seen, ("rental", "customer", "asset"))
    finish_nested_seen_counts(unattributed, stray, ("rental", "customer"))
    ordinary = store.fetch_one(
        """
        SELECT COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS cents
        FROM payments
        WHERE kind = 'refund' AND lower(note) NOT LIKE ?
          AND created_at >= ? AND created_at < ?
        """,
        (_REFUND_MARKER, start_text, end_text),
    )
    return dict(
        monthly=monthly,
        category_rentals=category_rentals,
        category_assets=category_assets,
        retired_deposit=retired_deposit,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
        window_deposit_rental_count=window_rows["taken"],
        window_refund_payment_count=window_rows["refunded"],
        ordinary_refund_count=int(ordinary["n"]) if ordinary else 0,
        ordinary_refund_cents=int(ordinary["cents"]) if ordinary else 0,
    )
