"""Reading a category utilisation series: intervals, months, slope.

Booked, maintenance and transfer intervals merge, clip to each
calendar month and subtract in priority order so a category-month's
exposure splits exactly. Percentages are exact fractions rounded
half-up only for reporting; the slope and band read the exact
values. The report module stays loading and assembly only.
"""

from __future__ import annotations

from datetime import datetime

from kitward.scoped_trend_support import cohort_blank_fn
from kitward.trend_support import UTILIZATION_BANDS as BANDS
from kitward.trend_support import UTILIZATION_DIRECTIONS as DIRECTIONS
from kitward.trend_support import UTILIZATION_SPLIT_KEYS as SPLIT_KEYS
from kitward.trend_support import Instant as Instant
from kitward.trend_support import calendar_months as months
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import clipped_intervals as clipped
from kitward.trend_support import interval_seconds as seconds
from kitward.trend_support import moment_fn
from kitward.trend_support import rounded as rounded
from kitward.trend_support import series_slope as slope
from kitward.trend_support import shown_percent as shown
from kitward.trend_support import subtract_intervals as subtract
from kitward.trend_support import utilization_band as band
from kitward.trend_support import utilization_percent as percent

__all__ = [
    "BANDS",
    "DIRECTIONS",
    "SPLIT_KEYS",
    "Interval",
    "band",
    "clipped",
    "moment",
    "months",
    "percent",
    "seconds",
    "shown",
    "slope",
    "subtract",
]

Interval = tuple[datetime, datetime]

moment = moment_fn("explicit")

blank_month = cohort_blank_fn(
    ("zero", (f"{key}_seconds" for key in SPLIT_KEYS)),
    ("zero", "asset_count active_assets idle_assets reservation_lines"),
)
