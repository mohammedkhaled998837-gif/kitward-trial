"""Asset late trend reading: rates, direction and flags per series.

The reading layer behind the asset late trend report: the monthly
late rate read in percentage points over returned months only, with
an exact least-squares slope against calendar month index, halves and
momentum pooling late over returns, and the deterministic flags
beside one asset's figures.
"""

from __future__ import annotations

from kitward.trend_support import pooled_rate_fn as _pooled_rate_fn
from kitward.trend_support import rate_reasons_fn as _rate_reasons_fn
from kitward.trend_support import rate_series_trend_fn as _rate_trend_fn
from kitward.trend_support import returns_direction

DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improvement",
    "insufficient_data",
    "no_returns",
)
_SEVERE_LATE_DAYS = 8

__all__ = [
    "DIRECTIONS",
    "direction",
    "pooled_rate",
    "reasons",
    "trend",
]


direction = returns_direction


pooled_rate = _pooled_rate_fn(("late",), "returns")

trend = _rate_trend_fn(
    numerator_keys=("late",),
    denominator_key="returns",
    names=(
        "returns late late_rate_percent returned_months "
        "months_with_late longest_late_streak longest_clean_streak"
    ),
    direction_fn=direction,
)


reasons = _rate_reasons_fn(
    "no_returns",
    lambda e: (
        (int(e["late"]) == 0, "no_late_returns"),
        (
            e["_exact_rate"] is not None and e["_exact_rate"] >= 25 and int(e["returns"]) >= 4,
            "high_late_rate",
        ),
        (int(e["max_late_days"]) >= _SEVERE_LATE_DAYS, "severe_late"),
        (int(e["variance_cents"]) < 0, "fees_waived"),
    ),
    tail=lambda e: (int(e["still_out_overdue"]) > 0, "still_out_overdue"),
)
