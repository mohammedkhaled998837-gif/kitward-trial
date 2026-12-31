"""Cost structure support: validation, months and exact presentation.

Split from :mod:`kitward.cost_structure` at the support seam: the
boundary checks, month labels, cost band and exact half-away-from-
zero presentation helpers the cost structure report is assembled
from.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from kitward.asset_report_support import UNATTRIBUTED as UNATTRIBUTED
from kitward.timeparse import month_labels
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import moment as moment
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

COMPONENTS = ("maintenance", "writeoffs", "credits")


def months(start: datetime, end: datetime) -> list[str]:
    return month_labels(start, end, include_end_month=end.day > 1, max_months=600)


def band(total_cost: int, net_revenue: int) -> str:
    if net_revenue <= 0:
        return "unrated"
    ratio = Fraction(total_cost * 100, net_revenue)
    if ratio <= 20:
        return "lean"
    if ratio <= 40:
        return "moderate"
    return "heavy" if ratio <= 70 else "critical"
