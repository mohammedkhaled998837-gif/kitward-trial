"""Trend reading for the asset cancellation trend report."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend_cohort import LOST as _LOST
from kitward.trend_support import banded_direction as _banded_direction
from kitward.trend_support import pooled_rate_fn as _pooled_rate_fn
from kitward.trend_support import rate_reasons_fn as _rate_reasons_fn
from kitward.trend_support import rate_series_trend_fn as _rate_trend_fn
from kitward.trend_support import rate_slope as slope

__all__ = ["direction", "pooled_rate", "reasons", "slope", "total", "trend"]


def direction(slope: Fraction, booked_months: int, bookings: int) -> str:
    return _banded_direction(
        slope,
        booked_months,
        bookings,
        empty="no_bookings",
        rising=("strong_worsening", "worsening"),
        falling=("strong_improvement", "improving"),
    )


def total(months: list[dict[str, Any]], key: str) -> int:
    return sum(int(month[key]) for month in months)


pooled_rate = _pooled_rate_fn(_LOST, "bookings")

trend = _rate_trend_fn(
    numerator_keys=_LOST,
    denominator_key="bookings",
    names=(
        "bookings lost cancellation_rate_percent booked_months "
        "months_with_cancellations longest_cancellation_streak longest_quiet_streak"
    ),
    direction_fn=direction,
)


reasons = _rate_reasons_fn(
    "no_bookings",
    lambda e: (
        (int(e["lost"]) == 0, "no_cancellations"),
        (
            e["_exact_rate"] is not None and e["_exact_rate"] >= 25 and int(e["bookings"]) >= 4,
            "high_cancellation",
        ),
        (
            int(e["notice_known"]) > 0 and int(e["short_notice"]) * 2 > int(e["notice_known"]),
            "short_notice",
        ),
        (int(e["unknown_notice"]) > 0, "unknown_notice"),
        (int(e["draft"]) > 0 and int(e["lost"]) == 0, "drafts_only"),
    ),
)
