"""Depot revenue trend: monthly billed revenue per depot over time.

Read-only, half-open window ``[starts_at, ends_at)``; a charge belongs to the UTC month it was
created in, the revenue breakdown's recording basis, so depot months sum cent-for-cent to that
report. Each charge splits evenly across its rental's lines, truncating toward zero with the
sign-carrying remainder on the first line by depot then asset code (the house rule), and a depot
collects its lines' shares. A rental with no lines sits on an ``unattributed`` row, shown only
when such a charge exists, so rows plus unattributed reconcile to every charge. Depot is the
asset's current register home; with no register history, a transferred asset's past revenue
follows its present home. Positive shares are gross, negative shares credits; the mix splits net
into core (``rental`` + ``delivery``), friction (``late`` + ``damage`` + ``cleaning``) and
``other``. Deposits (custody) and payments (cash) never appear: this is billed revenue. Months
are zero-filled UTC calendar months, partly covered ones ``complete: False`` and never scaled
up; silent months are real zeros. The trend line is a least-squares fit of monthly net, exact
fractions at two decimals; direction compares slope with mean absolute monthly net (beyond five
percent per month ``improving``/``declining``, inside ``stable``, fewer than two active months
``insufficient_data``). Momentum and share movement compare the second half with the first;
volatility is the population standard deviation, its coefficient shown only against a positive
mean. Every registered depot appears, inactive flagged; rows rank by net, gross, code;
``limit`` caps that list only and a depot filter keeps the fleet rank. Exact cents throughout.
"""

from __future__ import annotations

from typing import Any

from kitward.depot_revenue_trend_cohort import KINDS as _KINDS
from kitward.depot_revenue_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_revenue_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_revenue_trend_cohort import allocations as _allocations
from kitward.depot_revenue_trend_cohort import blank_month as _blank_month
from kitward.depot_revenue_trend_reading import reasons as _reasons
from kitward.depot_revenue_trend_reading import trend as _trend
from kitward.depot_revenue_trend_reading import walk as _walk
from kitward.depot_revenue_trend_support import Instant
from kitward.depot_revenue_trend_support import checked_limit as _checked_limit
from kitward.depot_revenue_trend_support import moment as _moment
from kitward.depot_revenue_trend_support import month_segments as _month_segments
from kitward.depot_revenue_trend_support import percent as _percent
from kitward.depot_trend_report import depot_allocation_report_fn
from kitward.trend_support import UTILIZATION_DIRECTIONS as _DIRECTIONS

__all__ = [
    "Instant",
    "depot_revenue_trend",
    "depot_revenue_trend_report",
    "depot_revenue_trend_rows",
]


def _month_extra(month: dict[str, Any], _fleet_month: dict[str, Any]) -> None:
    month["credit_rate_percent"] = _percent(
        int(month["credits_cents"]), int(month["gross_revenue_cents"])
    )
    month["friction_share_percent"] = _percent(
        int(month["friction_cents"]), int(month["net_cents"])
    )


def _entry_after_halves(entry: dict[str, Any]) -> None:
    entry["credit_rate_percent"] = _percent(
        int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
    )
    entry["friction_share_percent"] = _percent(
        int(entry["friction_cents"]), int(entry["net_cents"])
    )


depot_revenue_trend_report, depot_revenue_trend, depot_revenue_trend_rows = (
    depot_allocation_report_fn(
        name="depot_revenue_trend_report",
        doc="""Monthly revenue trend per depot; read-only.

        Fractional, naive or offset-less instants and reversed, empty or
        over-ten-year windows are refused. ``depot_code`` lists only that
        depot at its fleet rank (unknown ``depot_not_found``;
        ``unattributed`` names the no-line row when it exists); fleet
        months and totals always cover every depot.
        """,
        moment=_moment,
        checked_limit=_checked_limit,
        month_segments=_month_segments,
        percent=_percent,
        allocations=_allocations,
        blank_month=_blank_month,
        fill_keys=_SUM_KEYS,
        entry_sum_keys=_SUM_KEYS,
        totals_sum_keys=(*_SUM_KEYS, "charge_count"),
        kinds=_KINDS,
        unattributed=_UNATTRIBUTED,
        walk=_walk,
        trend=_trend,
        reasons=_reasons,
        directions=_DIRECTIONS,
        headline_key="net_cents",
        share_key="share_of_fleet_net_percent",
        entry_share_key="net_share_percent",
        first_half_key="first_half_net_cents",
        second_half_key="second_half_net_cents",
        month_extra=_month_extra,
        entry_after_halves=_entry_after_halves,
        active_month=lambda month: month["charge_count"],
        active_entry=lambda entry: entry["charge_count"],
        rank_key=lambda e: (
            -int(e["net_cents"]),
            -int(e["gross_revenue_cents"]),
            str(e["depot_code"]),
        ),
        unattributed_total_key="unattributed_net_cents",
        rows_options=dict(
            required_entry_keys=("depot_code",), required_period_keys=("month", "net_cents")
        ),
    )
)
