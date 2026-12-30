"""Asset insurance trend reading: trend, rates, decoration, flags."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.timeparse import parse_instant
from kitward.trend_support import after_retirement as _after_retirement
from kitward.trend_support import decorate_series as _decorate_series
from kitward.trend_support import flags
from kitward.trend_support import per_count as _per_count
from kitward.trend_support import percent as _percent
from kitward.trend_support import seconds_days as _seconds_days
from kitward.trend_support import series_trend_fn as _series_trend_fn

__all__ = ["decorate", "rates", "reasons", "segment_seconds", "trend"]


def segment_seconds(segment: Mapping[str, Any]) -> int:
    starts = parse_instant(str(segment["starts_at"]), field="starts_at")
    ends = parse_instant(str(segment["ends_at"]), field="ends_at")
    return int((ends - starts).total_seconds())


trend = _series_trend_fn(value_key="premium_cents", count_key="policy_count", label="premium")


def rates(cell: Mapping[str, Any]) -> dict[str, Any]:
    """Cover/premium rates from exact figures; unjudgeable ``None``."""
    policies = int(cell["policy_count"])
    covered = int(cell["covered_seconds"])
    gap = int(cell["gap_seconds"])
    return dict(
        average_premium_cents=_per_count(int(cell["premium_cents"]), policies),
        average_excess_cents=_per_count(int(cell["excess_cents"]), policies),
        coverage_percent=_percent(covered, covered + gap),
        covered_days=_seconds_days(covered, "0.01"),
        gap_days=_seconds_days(gap, "0.01"),
    )


def decorate(
    months: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    scope_premium: list[int] | None,
) -> None:
    """Gap, cumulative premium, change, rates, trailing average."""

    def gap(index: int, month: dict[str, Any]) -> None:
        month["gap_seconds"] = segment_seconds(segments[index]) - int(month["covered_seconds"])

    _decorate_series(
        months,
        value_key="premium_cents",
        label="premium",
        scope=scope_premium,
        extra=lambda month, premium: rates(month),
        extra_after_trailing=True,
        before=gap,
    )


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    checks = [
        (entry["direction"] == "growing", "premium_growing"),
        (entry["direction"] == "declining", "premium_declining"),
        (not entry["policy_count"] and not entry["covered_seconds"], "no_cover"),
        (
            bool(entry["policy_count"]) and entry["active_month_count"] == 1,
            "single_active_month",
        ),
        (
            entry["status"] == "available" and bool(entry["gap_seconds"]),
            "coverage_gap_present",
        ),
        (bool(entry["expiring_count"]), "expiring_policies_present"),
        (bool(entry["zero_premium_count"]), "zero_premium_present"),
        (
            bool(entry["premium_cents"])
            and int(entry["excess_cents"]) > int(entry["premium_cents"]),
            "excess_exceeds_premium",
        ),
        _after_retirement(entry, "covered_seconds", "cover_after_retirement"),
    ]
    return flags(checks)
