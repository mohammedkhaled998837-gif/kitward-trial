"""Depot revenue trend reading: trend figures, month walk and
deterministic reasons over the monthly billed revenue the cohort loader
aggregates. The exact money-series arithmetic lives in
``scoped_trend_support``. Pure functions; no store access.
"""

from __future__ import annotations

from kitward.depot_revenue_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_revenue_trend_support import change_percent as _change_percent
from kitward.scoped_trend_support import money_trend_fn, money_walk_fn, revenue_reasons_fn
from kitward.trend_support import UTILIZATION_DIRECTIONS

DIRECTIONS = UTILIZATION_DIRECTIONS


trend = money_trend_fn(
    "net",
    "charge_count",
    streak_mode="trailing",
    volatility_mode="float",
    momentum_percent=_change_percent,
    half_detail=True,
)
walk = money_walk_fn("net", _change_percent)


reasons = revenue_reasons_fn(
    "inactive_depot",
    lambda e: not e["active"] and e["depot_code"] != _UNATTRIBUTED,
)
