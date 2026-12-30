"""Category revenue trend cohort: charge loading and house-rule splitting.

The loading layer behind ``category_revenue_trend``: the shared
revenue allocation engine splits each charge across its lines,
the remainder on the first line by depot then asset code. Category
is the asset's current register value.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_report_support import CHARGE_KINDS as KINDS
from kitward.asset_report_support import UNATTRIBUTED as UNATTRIBUTED
from kitward.scoped_trend_support import REVENUE_GROUP as GROUP
from kitward.scoped_trend_support import REVENUE_SUM_KEYS as SUM_KEYS
from kitward.scoped_trend_support import revenue_allocations as _revenue_allocations
from kitward.scoped_trend_support import scoped_blank_month_fn
from kitward.store import Store
from kitward.trend_support import split_share as split

__all__ = ["GROUP", "KINDS", "SUM_KEYS", "UNATTRIBUTED", "allocations", "blank_month", "split"]

blank_month = scoped_blank_month_fn(SUM_KEYS, ("charge_count", "rental_count"))

_LINES_QUERY = (
    "SELECT rl.reservation_id AS reservation_id, cat.code AS category_code "
    "FROM reservation_lines rl JOIN ("
    "SELECT DISTINCT rt.reservation_id AS reservation_id FROM charges c "
    "JOIN rentals rt ON rt.id = c.rental_id "
    "WHERE c.created_at >= ? AND c.created_at < ?) wc "
    "ON wc.reservation_id = rl.reservation_id "
    "JOIN assets a ON a.id = rl.asset_id "
    "JOIN categories cat ON cat.id = a.category_id "
    "JOIN depots d ON d.id = a.depot_id "
    "ORDER BY d.code, a.code"
)


def allocations(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Per-category and fleet monthly aggregates."""
    return _revenue_allocations(store, start_text, end_text, _LINES_QUERY, "category_code")
