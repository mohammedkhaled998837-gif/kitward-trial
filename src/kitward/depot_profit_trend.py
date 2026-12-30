"""Depot profit trend: monthly operating profit per depot over time.

Read-only, half-open window ``[starts_at, ends_at)``. The monthly walk is
the recorded one from :mod:`kitward.profit_waterfall`, cut by depot and UTC
month: gross charges created in the month less credits is net revenue,
less ``done`` maintenance starting in the month is gross profit, less
write-offs recorded in the month is operating profit. Each charge splits
evenly across its rental's lines, truncating toward zero with the
sign-carrying remainder on the first line by depot then asset code (the
house rule); positive shares are gross, negative shares credits. Charges
on rentals with no lines, and every write-off (which names a customer, not
a depot), sit on an ``unattributed`` row shown only when either exists, so
rows reconcile to the fleet cent for cent. Scheduled/in-progress
maintenance is a committed memo, never subtracted; deposits are custody
and payments are cash, so neither appears; no depreciation is modelled
(that is :mod:`kitward.depot_profitability`'s economic view) and no
payroll, rent or fuel ledger exists to invent. Depot is the asset's
current register home, so a transferred asset's past follows its present
home. Every depot appears, inactive flagged; months are zero-filled UTC
calendar months, partly covered ones ``complete: False``, never scaled.
The trend is a least-squares fit of monthly operating profit, exact
fractions at two decimals; direction compares slope with mean absolute
profit (beyond 5% per month ``improving``/``declining``, inside
``stable``, under two active months ``insufficient_data``); momentum and
share movement compare halves; volatility is the population standard
deviation. Bands read the exact margin: ``strong`` >= 25%, ``healthy``
>= 10%, ``thin`` above zero, ``break_even``, ``loss_making``,
``no_revenue`` when net is not positive. Rows rank by operating profit,
net, code; ``limit`` caps that list only. Exact cents throughout.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.depot_profit_trend_cohort import COUNT_KEYS as _COUNT_KEYS
from kitward.depot_profit_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_profit_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_profit_trend_cohort import allocations as _allocations
from kitward.depot_profit_trend_reading import DIRECTIONS as _DIRECTIONS
from kitward.depot_profit_trend_reading import reasons as _reasons
from kitward.depot_profit_trend_reading import trend as _trend
from kitward.depot_profit_trend_reading import walk as _walk
from kitward.depot_profit_trend_support import Instant
from kitward.depot_profit_trend_support import band as _band
from kitward.depot_profit_trend_support import checked_limit as _checked_limit
from kitward.depot_profit_trend_support import moment as _moment
from kitward.depot_profit_trend_support import month_segments as _month_segments
from kitward.depot_profit_trend_support import percent as _percent
from kitward.depot_trend_report import depot_allocation_report_fn
from kitward.ledger_rows import CHARGE_KINDS as _KINDS

__all__ = ["Instant", "depot_profit_trend", "depot_profit_trend_report", "depot_profit_trend_rows"]


def _blank_month(segment: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "month": segment["month"],
        "complete": segment["complete"],
        **dict.fromkeys(_SUM_KEYS, 0),
        **dict.fromkeys(_COUNT_KEYS, 0),
        "charge_count": 0,
        "rental_count": 0,
    }


def _month_extra(month: dict[str, Any], _fleet_month: dict[str, Any]) -> None:
    net = int(month["net_revenue_cents"])
    month["operating_margin_percent"] = _percent(int(month["operating_profit_cents"]), net)
    month["maintenance_share_percent"] = _percent(int(month["maintenance_cents"]), net)
    month["credit_rate_percent"] = _percent(
        int(month["credits_cents"]), int(month["gross_revenue_cents"])
    )


def _entry_before_share(entry: dict[str, Any]) -> None:
    net, operating = int(entry["net_revenue_cents"]), int(entry["operating_profit_cents"])
    entry["band"] = _band(net, operating)
    entry["operating_margin_percent"] = _percent(operating, net)
    entry["maintenance_share_percent"] = _percent(int(entry["maintenance_cents"]), net)
    entry["credit_rate_percent"] = _percent(
        int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
    )


def _fleet_extra(fleet_month: dict[str, Any]) -> None:
    fleet_month["operating_margin_percent"] = _percent(
        int(fleet_month["operating_profit_cents"]), int(fleet_month["net_revenue_cents"])
    )


depot_profit_trend_report, depot_profit_trend, depot_profit_trend_rows = depot_allocation_report_fn(
    name="depot_profit_trend_report",
    doc="""Monthly operating profit trend per depot; read-only. Bad instants and
        reversed/empty/over-ten-year windows refused; ``depot_code`` lists only
        that depot at fleet rank (unknown ``depot_not_found``).""",
    moment=_moment,
    checked_limit=_checked_limit,
    month_segments=_month_segments,
    percent=_percent,
    allocations=_allocations,
    blank_month=_blank_month,
    fill_keys=(*_SUM_KEYS, *_COUNT_KEYS),
    entry_sum_keys=(*_SUM_KEYS, *_COUNT_KEYS),
    totals_sum_keys=(*_SUM_KEYS, *_COUNT_KEYS, "charge_count"),
    kinds=_KINDS,
    unattributed=_UNATTRIBUTED,
    walk=_walk,
    trend=_trend,
    reasons=_reasons,
    directions=_DIRECTIONS,
    headline_key="operating_profit_cents",
    share_key="share_of_fleet_operating_profit_percent",
    entry_share_key="operating_profit_share_percent",
    first_half_key="first_half_operating_profit_cents",
    second_half_key="second_half_operating_profit_cents",
    month_extra=_month_extra,
    entry_before_share=_entry_before_share,
    fleet_extra=_fleet_extra,
    active_month=lambda month: month["charge_count"] or month["maintenance_order_count"],
    active_entry=lambda entry: entry["charge_count"] or entry["maintenance_order_count"],
    rank_key=lambda e: (
        -int(e["operating_profit_cents"]),
        -int(e["net_revenue_cents"]),
        str(e["depot_code"]),
    ),
    unattributed_total_key="unattributed_operating_profit_cents",
    top_skip_unattributed=True,
    rows_options=dict(
        entry_fields=("depot_code", "rank", "direction", "band"),
        required_entry_keys=("depot_code",),
        required_period_keys=("month", "operating_profit_cents"),
    ),
)
