"""Support helpers for the weekly booked-utilization trend.

Boundary checking for the anchor instant, the week and fleet
constants, and the exact percentage, slope and direction arithmetic
the trend report is assembled from.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from kitward.asset_report_support import RENTABLE as RENTABLE
from kitward.asset_report_support import WEEK as WEEK
from kitward.timeparse import aware_instant
from kitward.trend_support import Instant as Instant

SECONDS_PER_WEEK = 7 * 24 * 60 * 60


def instant(value: Instant, *, field: str) -> datetime:
    """An aware whole-second instant; fractional seconds are refused.

    ``parse_instant`` truncates fractional text, which could move an
    anchor across a Monday boundary, so the fraction is refused here
    rather than silently dropped.
    """
    return aware_instant(value, field=field, fractional="whole")


def percent(booked: int, capacity: int) -> Fraction | None:
    if capacity <= 0:
        return None
    return Fraction(booked * 100, capacity)


def direction(delta: Fraction | None) -> str | None:
    if delta is None:
        return None
    if delta > 0:
        return "up"
    if delta < 0:
        return "down"
    return "flat"
