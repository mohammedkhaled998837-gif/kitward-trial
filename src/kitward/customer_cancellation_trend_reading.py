"""Reading a customer cancellation series: slope, halves, reasons.

The exact pooled-rate arithmetic lives in ``scoped_trend_support``;
this module names the cancellation reading of it and keeps the
direction thresholds and reason checks beside one customer's entry.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.scoped_trend_support import maybe_rounded as maybe
from kitward.scoped_trend_support import pooled_rate as pooled_rate
from kitward.scoped_trend_support import pooled_rate_trend_fn, rate_direction_fn, rate_reason_tail

__all__ = ["DIRECTIONS", "direction", "maybe", "pooled_rate", "reasons", "trend"]

DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improving",
    "insufficient_data",
    "no_cancellations",
    "no_bookings",
)


direction = rate_direction_fn("no_bookings", "no_cancellations")

trend = pooled_rate_trend_fn(
    "bookings cancelled kept cancellation_rate_percent booked_months "
    "cancelling_months longest_cancelling_streak",
    "no_bookings no_cancellations",
)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    direction_name = str(entry["direction"])
    if direction_name == "no_bookings":
        return ["blocked_customer", "no_bookings"] if entry["blocked"] else ["no_bookings"]
    rate = entry["cancellation_rate_percent"]
    known_notice = int(entry["cancelled"]) - int(entry["unknown_notice_count"])
    checks = (
        (bool(entry["blocked"]), "blocked_customer"),
        (direction_name in ("strong_worsening", "worsening"), "cancellation_rate_rising"),
        (direction_name in ("strong_improving", "improving"), "cancellation_rate_falling"),
        (rate is not None and rate >= 30, "high_cancellation_rate"),
        (int(entry["cancelled"]) >= 3, "repeat_canceller"),
        (known_notice > 0 and int(entry["short_notice_count"]) * 2 >= known_notice, "short_notice"),
        (int(entry["unknown_notice_count"]) > 0, "unknown_notice"),
        *rate_reason_tail(entry, "booked_months"),
    )
    return [name for applies, name in checks if applies]
