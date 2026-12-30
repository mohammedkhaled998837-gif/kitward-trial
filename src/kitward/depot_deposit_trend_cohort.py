"""Cohort loading for the depot deposit trend report.

Per-depot monthly custody shares in scope, plus reconciliation:
deposits taken at checkout and deposit refunds handed back, split
evenly across each rental's lines, with out-of-category and
line-less shares totalled beside the scope figures.
"""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import (
    aggregate_setup,
    blank_month_cells,
    finish_nested_seen_counts,
    finish_seen_counts,
    scoped_blank_month_fn,
    split_parts,
)
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow

SUM_KEYS = ("taken_cents", "refunded_cents", "net_movement_cents", "deposit_count", "refund_count")
# Ledger deposit-refund marker, matched case-insensitively as there.
REFUND_MARKER = "deposit refund%"


blank_month = scoped_blank_month_fn(SUM_KEYS, ("rental_count", "customer_count", "asset_count"))


def add_flow(month: dict[str, Any], flow: str, share: int) -> None:
    month[f"{flow}_cents"] += share
    month["net_movement_cents"] += share if flow == "taken" else -share
    month["deposit_count" if flow == "taken" else "refund_count"] += 1


def deposit_flows(
    store: Store, start_text: str, end_text: str
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Window custody flows: deposits taken at checkout, then refunds.

    Taken rows carry the rental, its customer and the held amount;
    refunded rows the marker refunds recorded in the window.
    """
    return [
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
                (REFUND_MARKER, start_text, end_text),
            ),
        ),
    ]


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly custody shares in scope, plus reconciliation:
    three set-based queries (lines, deposits taken, deposit refunds);
    out-of-category and line-less shares are totalled beside."""
    start_text, end_text, segments = cohort
    blank, monthly, scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    seen: dict[tuple[int, str], dict[str, set[int]]] = {}
    depot_rentals: dict[int, set[int]] = {}
    depot_assets: dict[int, set[int]] = {}
    unattributed = blank_month_cells(blank, blank_month)
    stray: dict[str, dict[str, set[int]]] = {m: {"rental": set(), "customer": set()} for m in blank}
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    lines_by_rental: dict[int, list[tuple[int, int, str]]] = {}
    for row in store.fetch_all(
        """
        SELECT rt.id AS rental_id, rl.asset_id, a.depot_id,
               c.code AS category_code
        FROM rentals rt
        JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE (rt.checked_out_at >= ? AND rt.checked_out_at < ?
               AND rt.deposit_held_cents > 0)
           OR rt.id IN (SELECT p.rental_id FROM payments p
               WHERE p.kind = 'refund' AND lower(p.note) LIKE ?
                 AND p.created_at >= ? AND p.created_at < ?)
        ORDER BY rt.id, d.code, a.code
        """,
        (start_text, end_text, REFUND_MARKER, start_text, end_text),
    ):
        lines_by_rental.setdefault(int(row["rental_id"]), []).append(
            (int(row["asset_id"]), int(row["depot_id"]), str(row["category_code"]))
        )
    flows = deposit_flows(store, start_text, end_text)
    window_rows = {"taken": 0, "refunded": 0}
    for flow, rows in flows:
        for row in rows:
            month, amount = str(row["month"]), int(row["amount_cents"])
            window_rows[flow] += 1
            add_flow(window, flow, amount)
            rental_id = row["rental_id"]
            if rental_id is not None:
                window_rentals.add(int(rental_id))
            lines = lines_by_rental.get(int(rental_id), []) if rental_id is not None else []
            if not lines:
                add_flow(unattributed[month], flow, amount)
                if rental_id is not None:
                    stray[month]["rental"].add(int(rental_id))
                stray[month]["customer"].add(int(row["customer_id"]))
                continue
            for part, (asset_id, depot_id, line_category) in split_parts(amount, lines):
                if category is not None and line_category != category:
                    add_flow(outside, flow, part)
                    continue
                cell = monthly.setdefault((depot_id, month), blank_month(blank[month]))
                add_flow(cell, flow, part)
                cell_seen = seen.setdefault(
                    (depot_id, month), {"rental": set(), "customer": set(), "asset": set()}
                )
                cell_seen["rental"].add(int(rental_id))
                cell_seen["customer"].add(int(row["customer_id"]))
                cell_seen["asset"].add(asset_id)
                depot_rentals.setdefault(depot_id, set()).add(int(rental_id))
                depot_assets.setdefault(depot_id, set()).add(asset_id)
                scope_rentals_by_month[month].add(int(rental_id))
    finish_nested_seen_counts(monthly, seen, ("rental", "customer", "asset"))
    finish_seen_counts(
        unattributed,
        {
            "rental_count": {month: sets["rental"] for month, sets in stray.items()},
            "customer_count": {month: sets["customer"] for month, sets in stray.items()},
        },
    )
    ordinary = store.fetch_one(
        """
        SELECT COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS cents
        FROM payments
        WHERE kind = 'refund' AND lower(note) NOT LIKE ?
          AND created_at >= ? AND created_at < ?
        """,
        (REFUND_MARKER, start_text, end_text),
    )
    return dict(
        monthly=monthly,
        depot_rentals=depot_rentals,
        depot_assets=depot_assets,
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
