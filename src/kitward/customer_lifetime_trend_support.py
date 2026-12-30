"""Support layer for the customer lifetime value trend report.

Boundary checks (whole-second aware instants, the row cap) and the
least-squares trend reading over monthly increments. Exact
half-away-from-zero presentation and UTC month segmentation are the
shared trend helpers, re-exported under the names this report already
uses. The report assembly in
:mod:`kitward.customer_lifetime_trend` builds on these; cohort
loading lives in :mod:`kitward.customer_lifetime_trend_cohort`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.scoped_trend_support import money_series_fit, scoped_moment
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import month_segments as month_segments
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str
moment = scoped_moment


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction and silent streak over monthly increments."""
    increments = [int(month["increment_net_cents"]) for month in months]
    active = [month for month in months if month["active"]]
    mean, _mean_absolute, slope, _intercept, direction = money_series_fit(
        increments, len(active), up_label="improving"
    )
    silent_streak = 0
    for month in reversed(months):
        if month["active"]:
            break
        silent_streak += 1
    return {
        "active_month_count": len(active),
        "last_active_month": active[-1]["month"] if active else None,
        "silent_streak_months": silent_streak,
        "mean_monthly_increment_cents": rounded(mean),
        "slope_cents_per_month": None if slope is None else rounded(slope),
        "direction": direction,
    }
