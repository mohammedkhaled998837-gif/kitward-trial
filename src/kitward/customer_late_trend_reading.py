"""Customer late trend reading: slope, direction and reasons.

The exact pooled-rate arithmetic lives in ``scoped_trend_support``;
this module names the late-return reading of it and keeps the
direction thresholds and reason flags beside one customer's entry.
Read-only."""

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
    "no_late_returns",
    "no_returns",
)


direction = rate_direction_fn("no_returns", "no_late_returns")

trend = pooled_rate_trend_fn(
    "returns late on_time late_rate_percent returned_months late_months longest_late_streak",
    "no_returns no_late_returns",
)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    direction_name = str(entry["direction"])
    if direction_name == "no_returns":
        return ["blocked_customer", "no_returns"] if entry["blocked"] else ["no_returns"]
    rate = entry["late_rate_percent"]
    checks = (
        (bool(entry["blocked"]), "blocked_customer"),
        (direction_name in ("strong_worsening", "worsening"), "late_rate_rising"),
        (direction_name in ("strong_improving", "improving"), "late_rate_falling"),
        (rate is not None and rate >= 30, "high_late_rate"),
        (int(entry["late"]) >= 3, "repeat_late"),
        (int(entry["max_late_days"] or 0) >= 7, "severe_late"),
        (int(entry["late_variance_cents"]) < 0, "fees_waived"),
        (int(entry["late_variance_cents"]) > 0, "extra_charged"),
        *rate_reason_tail(entry, "returned_months"),
    )
    return [name for applies, name in checks if applies]
