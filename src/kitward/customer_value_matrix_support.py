"""Support layer for the customer value matrix.

Band/trend vocabulary, the ``as_of`` and ``limit`` boundary checks,
exact two-decimal presentation, and the band and trend judgements
themselves. Decisions use exact fractions, so exactly a tenth of
rated value is ``high`` and exactly a tenth of growth is
``growing``; presentation rounds half-up only at the edge.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction

from kitward.asset_report_support import DAY_SECONDS as SECONDS_PER_DAY
from kitward.markers import evaluation_instant_fn
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import threshold_band

__all__ = [
    "BANDS",
    "CELLS",
    "SECONDS_PER_DAY",
    "TRENDS",
    "YEAR",
    "band",
    "evaluation_instant",
    "trend",
]

BANDS = ("high", "medium", "low")
TRENDS = ("growing", "stable", "declining", "new")
CELLS = {
    ("high", "growing"): "stars",
    ("high", "stable"): "core",
    ("high", "declining"): "protect",
    ("high", "new"): "emerging_key",
    ("medium", "growing"): "rising",
    ("medium", "stable"): "steady",
    ("medium", "declining"): "slipping",
    ("medium", "new"): "promising",
    ("low", "growing"): "nurture",
    ("low", "stable"): "transactional",
    ("low", "declining"): "dormant",
    ("low", "new"): "trial",
}
YEAR = timedelta(days=365)


evaluation_instant = evaluation_instant_fn("as_of must be an aware datetime")


def band(value: int, rated_total: int) -> str:
    if rated_total <= 0:
        return "low"
    share = Fraction(value, rated_total)
    return threshold_band(share, ((Fraction(1, 10), "high"), (Fraction(1, 50), "medium")), "low")


def trend(first_checkout: datetime, recent: int, prior: int, moment: datetime) -> str:
    if first_checkout > moment - YEAR:
        return "new"
    if prior > 0:
        growth = Fraction(recent - prior, prior)
        if growth >= Fraction(1, 10):
            return "growing"
        if growth <= Fraction(-1, 10):
            return "declining"
        return "stable"
    return "growing" if recent > 0 else "declining"
