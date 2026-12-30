"""Support helpers for the depot growth report.

Exact presentation, the growth band and annualised readings, the
whole-second instant check, and booked-interval merging.
"""

from __future__ import annotations

import math
from datetime import datetime
from fractions import Fraction

from kitward import markers
from kitward.timeparse import Instant as Instant
from kitward.trend_support import MAX_WINDOW_DAYS as MAX_WINDOW_DAYS
from kitward.trend_support import merged_seconds as merged_seconds
from kitward.trend_support import rounded as two_decimals

ANNUALISED_MIN_DAYS = 90


def growth_percent(current: Fraction, prior: Fraction) -> float | None:
    """Change as a percent of prior; ``None`` unless prior is positive."""
    if prior <= 0:
        return None
    return two_decimals((current - prior) * 100 / prior)


def share(part: int, whole: int) -> float | None:
    return two_decimals(Fraction(part * 100, whole)) if whole > 0 else None


def moment(value: Instant, *, field: str) -> datetime:
    """A whole-second instant; fractional or offset-less refused."""
    result = markers.checked_moment(
        value,
        field=field,
        fractional_message=f"{field} must be a whole second",
        naive_message=f"{field} must carry an offset",
        type_message=f"{field} must be an aware datetime",
        micro_message=f"{field} must be a whole second",
    )
    assert result is not None  # a required instant never defaults
    return result


def band(current_net: int, prior_net: int) -> str:
    if prior_net == 0 and current_net == 0:
        return "dormant"
    if prior_net <= 0 and current_net > 0:
        return "new"
    if current_net < 0:
        return "negative"
    growth = Fraction(current_net - prior_net, prior_net) * 100
    for threshold, name in ((50, "surging"), (10, "growing"), (-10, "steady"), (-50, "shrinking")):
        if growth > threshold or (threshold > 0 and growth >= threshold):
            return name
    return "collapsing"


def annualised(current_net: int, prior_net: int, window_days: Fraction) -> float | None:
    if prior_net <= 0 or current_net <= 0 or window_days < ANNUALISED_MIN_DAYS:
        return None
    rate = (current_net / prior_net) ** (365 / float(window_days)) - 1
    if not math.isfinite(rate):
        return None
    return two_decimals(Fraction(rate).limit_denominator(10**12) * 100)
