"""Category deposit trend: monthly deposit custody movement per category.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
deposit aging (custody still held at an instant) and the payment
trend (settlement cash): this reads how deposit custody *moves*
through each category month by month -- deposits taken at checkout
against deposit refunds handed back, and whether the net movement
into custody is growing. A deposit belongs to its rental's UTC
checkout month at its recorded ``deposit_held_cents``; a refund
belongs to the UTC month it was recorded and is a refund payment
carrying the ``deposit refund`` marker, matched case-insensitively
exactly as the ledger matches it. Ordinary refunds are settlement
money, never custody, and are totalled beside the window figures
as excluded, never netted. Both flows split evenly across the
rental's lines, the sign-carrying remainder to the first line by
depot then asset code; each line's share lands in the asset's
category, so a mixed hire moves custody in both categories.
Line-less rentals are unattributed, never guessed. Category/depot
are current register values; a depot filter narrows scope to lines
homed there, a category filter lists only that category at fleet
rank. Every category appears, empty included.

Honest limits: refunds carry no business instant, only the time
they were recorded, so a refund month is a recording month.
Cumulative movement is movement inside the window only, not a
custody balance -- custody taken before the window is unknown
here, so refunds may legitimately exceed deposits taken in a
month. Zero-deposit rentals move no custody and are not counted.

Months are zero-filled; a partly covered month is ``complete:
False``, never scaled. The trend is a least-squares fit of monthly
net movement, exact fractions at two decimals; direction compares
slope with mean absolute net movement (beyond 5%/month
``growing``/``declining``, else ``stable``), fewer than two active
months is ``insufficient_data``, momentum compares halves. Rows
rank by deposits taken, net movement, code; ``limit`` caps the
list only. Money reconciles exactly: scope + unattributed +
out-of-scope equals every window flow. Scope counts are line
incidences; window counts are rental/payment rows.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.category_deposit_trend_cohort import aggregates as _aggregates
from kitward.category_trend_support import category_money_close as _category_money_close
from kitward.category_trend_support import category_money_open as _category_money_open
from kitward.depot_deposit_trend import _SUM_KEYS, _blank_month
from kitward.scoped_trend_support import category_entry_head as _category_entry_head
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.trend_engine import DepositSpec, finish_movement
from kitward.trend_support import Instant as Instant
from kitward.trend_support import TrendCall, trend_report

__all__ = [
    "Instant",
    "category_deposit_trend",
    "category_deposit_trend_report",
    "category_deposit_trend_rows",
]

# The report definition: metric, scope, explicit attribution rule.
SPEC = DepositSpec(
    scope="category",
    attribution="even_split_over_rental_lines_remainder_first_line",
    shape="movement",
)

_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "category", ("deposit_count", "refund_count")
)


@trend_report("category_code", "depot_code", "limit")
def category_deposit_trend_report(call: TrendCall) -> dict[str, Any]:
    """Monthly deposit custody movement per category; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    category_code, depot_code, limit = call.category_code, call.depot_code, call.limit
    checked_limit, wanted, depot, start_text, end_text, segments, categories, data = (
        _category_money_open(
            store,
            starts_at,
            ends_at,
            category_code,
            depot_code,
            limit,
            _aggregates,
            _checked_moment,
        )
    )
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        months = [
            dict(monthly.get((category_id, str(segment["month"]))) or _blank_month(segment))
            for segment in segments
        ]
        entries.append(
            dict(
                **_category_entry_head(category),
                retired_asset_deposit=category_id in data["retired_deposit"],
                months=months,
                rental_count=len(data["category_rentals"].get(category_id, set())),
                deposit_asset_count=len(data["category_assets"].get(category_id, set())),
                **_month_sums(months, _SUM_KEYS),
            )
        )
    fleet_months = _fleet_months(entries, data, segments)
    ranked, totals = finish_movement(SPEC, entries, fleet_months, data, segments)
    return _category_money_close(
        ranked, wanted, checked_limit, start_text, end_text, segments, fleet_months, totals, depot
    )


category_deposit_trend = _scoped_single_fn(
    category_deposit_trend_report,
    "category",
    "category_code",
    entries_key="categories",
)


category_deposit_trend_rows = _scoped_money_rows_fn(
    "category", "net_movement_cents", "category_deposit_trend_report", entries_key="categories"
)
