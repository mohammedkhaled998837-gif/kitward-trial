"""Support helpers for revenue quality: bounds, presentation, scoring.

The boundary checks refuse fractional text and offset-less instants
typed before the stored-moment check, and a row cap is refused
without rendering an absurd value. Presentation is exact: fractions
are rounded to two decimals half away from zero, percentages over a
non-positive total are ``None`` rather than invented, and scoring
shares are clamped to 0..1 only for the score -- the unclamped
percent is what the report shows. Bands follow the module rules:
no gross billing is ``no_revenue``, gross with non-positive net is
``negative_net``, then ``excellent``/``good``/``fair``/``poor`` by
score. Month labels are zero-filled UTC months intersecting the
half-open window.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction

from kitward.scoped_trend_support import scoped_moment
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str
moment = scoped_moment


def clamped_share(part: int, total: int) -> Fraction:
    """``part / total`` clamped to 0..1, for scoring only."""
    share = Fraction(part, total)
    return max(Fraction(0), min(Fraction(1), share))


def band(score: Fraction | None, gross: int, net: int) -> str:
    if gross <= 0:
        return "no_revenue"
    if net <= 0 or score is None:
        return "negative_net"
    if score >= 85:
        return "excellent"
    if score >= 70:
        return "good"
    if score >= 50:
        return "fair"
    return "poor"


def months(start: datetime, end: datetime) -> list[str]:
    """Zero-filled UTC month labels intersecting the half-open window."""
    labels = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0)
    last = (end - timedelta(seconds=1)).replace(day=1, hour=0, minute=0, second=0)
    while cursor <= last:
        labels.append(cursor.strftime("%Y-%m"))
        if cursor.month == 12:
            cursor = cursor.replace(year=cursor.year + 1, month=1)
        else:
            cursor = cursor.replace(month=cursor.month + 1)
    return labels
