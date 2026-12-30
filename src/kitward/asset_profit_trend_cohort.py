"""Cohort loading for the asset profit trend report.

Per-asset monthly charge, write-off and maintenance shares plus
unattributed months, exact cents throughout. Charges and write-offs
split evenly across their rental's lines, sign-carrying remainder to
the first line by depot then asset code; no-line rentals (or
write-offs with no rental) are unattributed, never guessed onto an
asset.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_state as _cohort_state
from kitward.trend_support import reservation_lines as _reservation_lines
from kitward.trend_support import split_share as split
from kitward.trend_support import stamp_seen_counts as _stamp_seen_counts

SUM_KEYS = (
    "gross_revenue_cents", "credits_cents", "net_revenue_cents", "maintenance_cents",
    "writeoff_cents", "depreciation_cents", "operating_profit_cents", "profit_cents",
    "charge_count", "maintenance_order_count", "writeoff_count",
)  # fmt: skip
STRAY_KEYS = (
    "gross_revenue_cents", "credits_cents", "net_revenue_cents",
    "writeoff_cents", "charge_count", "writeoff_count",
)  # fmt: skip


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count",))


def aggregates(
    store: Store, start_text: str, end_text: str, segments: list[dict[str, Any]]
) -> tuple[dict[tuple[int, str], dict[str, Any]], dict[str, dict[str, Any]], dict[str, int]]:
    """Per-asset monthly shares and unattributed months (exact cents)."""
    state = _cohort_state(segments, blank_month, SUM_KEYS)

    lines_by_reservation = _reservation_lines(
        store,
        "SELECT rt.reservation_id FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? "
        "UNION "
        "SELECT rt.reservation_id FROM payments p JOIN rentals rt ON rt.id = p.rental_id "
        "WHERE p.kind = 'writeoff' AND p.created_at >= ? AND p.created_at < ?",
        (start_text, end_text, start_text, end_text),
    )

    for charge in store.fetch_all(
        """
        SELECT ch.rental_id, rt.reservation_id, ch.amount_cents,
               substr(ch.created_at, 1, 7) AS month
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        WHERE ch.created_at >= ? AND ch.created_at < ? ORDER BY ch.id
        """, (start_text, end_text)):  # fmt: skip
        rental_id, month = int(charge["rental_id"]), str(charge["month"])
        state.scope_rentals_by_month[month].add(rental_id)
        amount = int(charge["amount_cents"])
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not lines:
            state.stray_rentals[month].add(rental_id)
            targets = [(state.unattributed[month], amount)]
        else:
            share, remainder = split(amount, len(lines))
            targets = [
                (state.cell(asset_id, month, blank_month), share + (remainder if index == 0 else 0))
                for index, asset_id in enumerate(lines)
            ]
            for asset_id in lines:
                state.track_seen(
                    asset_id, month, rental_id=rental_id, asset_rental=False, scope_rental=False
                )
        for cell, part in targets:
            if part > 0:
                cell["gross_revenue_cents"] += part
            elif part < 0:
                cell["credits_cents"] += -part
            cell["net_revenue_cents"] += part
            cell["charge_count"] += 1

    for writeoff in store.fetch_all(
        """
        SELECT rt.reservation_id, p.amount_cents, substr(p.created_at, 1, 7) AS month
        FROM payments p LEFT JOIN rentals rt ON rt.id = p.rental_id
        WHERE p.kind = 'writeoff' AND p.created_at >= ? AND p.created_at < ? ORDER BY p.id
        """, (start_text, end_text)):  # fmt: skip
        month, amount = str(writeoff["month"]), int(writeoff["amount_cents"])
        reservation_id = writeoff["reservation_id"]
        lines = [] if reservation_id is None else lines_by_reservation.get(int(reservation_id), [])
        if not lines:
            state.unattributed[month]["writeoff_cents"] += amount
            state.unattributed[month]["writeoff_count"] += 1
            continue
        share, remainder = split(amount, len(lines))
        for index, asset_id in enumerate(lines):
            cell = state.cell(asset_id, month, blank_month)
            cell["writeoff_cents"] += share + (remainder if index == 0 else 0)
            cell["writeoff_count"] += 1

    for row in store.fetch_all(
        """
        SELECT asset_id, substr(starts_at, 1, 7) AS month, COUNT(*) AS order_count,
               COALESCE(SUM(cost_cents), 0) AS cost_cents FROM maintenance_orders
        WHERE status = 'done' AND starts_at >= ? AND starts_at < ? GROUP BY asset_id, month
        """, (start_text, end_text)):  # fmt: skip
        cell = state.cell(int(row["asset_id"]), str(row["month"]), blank_month)
        cell["maintenance_cents"] += int(row["cost_cents"])
        cell["maintenance_order_count"] += int(row["order_count"])

    _stamp_seen_counts(
        state.monthly,
        state.unattributed,
        rentals_seen=state.rentals_seen,
        stray_rentals=state.stray_rentals,
    )
    return (
        state.monthly,
        state.unattributed,
        {m: len(s) for m, s in state.scope_rentals_by_month.items()},
    )
