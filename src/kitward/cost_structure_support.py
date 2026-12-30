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
from kitward.errors import ValidationError
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import moment as moment
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

COMPONENTS = ("maintenance", "writeoffs", "credits")


def months(start: datetime, end: datetime) -> list[str]:
    labels: list[str] = []
    year, month = start.year, start.month
    while (year, month) < (end.year, end.month) or (
        (year, month) == (end.year, end.month) and end.day > 1
    ):
        labels.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            year, month = year + 1, 1
        if len(labels) > 600:
            raise ValidationError("window spans more than 600 months", code="bad_window")
    return labels


def band(total_cost: int, net_revenue: int) -> str:
    if net_revenue <= 0:
        return "unrated"
    ratio = Fraction(total_cost * 100, net_revenue)
    if ratio <= 20:
        return "lean"
    if ratio <= 40:
        return "moderate"
    return "heavy" if ratio <= 70 else "critical"
