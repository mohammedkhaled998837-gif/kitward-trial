"""Asset profitability trend cohort: monthly charge and maintenance loading.

The loading layer behind ``asset_profitability_trend``: set-based queries
for charges in the window, their rentals' reservation lines in depot then
asset code order, and ``done`` maintenance starting in the window. Charge
shares split evenly across lines with the sign-carrying remainder to the
first line, matching the revenue breakdown; charges on rentals with no
lines are unattributed, so assets plus unattributed reconcile to every
charge in the window. Exact cents throughout.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store
from kitward.trend_support import SplitAggregate as _SplitAggregate
from kitward.trend_support import add_revenue_share as add_share
from kitward.trend_support import blank_month_fn as _blank_month_fn

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
SUM_KEYS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_revenue_cents",
    "maintenance_cents",
    "profit_cents",
    "charge_count",
    "maintenance_order_count",
)


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count",))


def aggregates(
    store: Store, start_text: str, end_text: str, segments: list[dict[str, Any]]
) -> tuple[
    dict[tuple[int, str], dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[int, dict[str, int]],
    dict[str, int],
    int,
    int,
]:
    """Per-asset monthly shares, unattributed months and kind totals.

    Three set-based queries (charges, their reservations' lines ordered
    depot then asset code, done maintenance); splitting is exact cents.
    """
    split = _SplitAggregate(segments, blank_month, SUM_KEYS, kind_keys=KINDS)
    rentals_by_month: dict[str, set[int]] = {month: set() for month in split.blank}
    charge_count = split.feed_charges(
        store,
        start_text,
        end_text,
        lambda cell, _kind, part: add_share(cell, part),
        to_window=False,
        on_charge=lambda charge: rentals_by_month[str(charge["month"])].add(
            int(charge["rental_id"])
        ),
    )
    split.finish()
    monthly, unattributed, kinds = split.monthly, split.unattributed, split.kinds

    for row in store.fetch_all(
        """
        SELECT asset_id, substr(starts_at, 1, 7) AS month, COUNT(*) AS order_count,
               COALESCE(SUM(cost_cents), 0) AS cost_cents
        FROM maintenance_orders
        WHERE status = 'done' AND starts_at >= ? AND starts_at < ?
        GROUP BY asset_id, month
        """,
        (start_text, end_text),
    ):
        asset_id, month = int(row["asset_id"]), str(row["month"])
        cell = split.cell(asset_id, month)
        cell["maintenance_cents"] += int(row["cost_cents"])
        cell["maintenance_order_count"] += int(row["order_count"])
    monthly_rentals = {month: len(seen) for month, seen in rentals_by_month.items()}
    return monthly, unattributed, kinds, monthly_rentals, charge_count, len(split.window_rentals)
