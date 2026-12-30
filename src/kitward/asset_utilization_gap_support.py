"""Support for the asset utilisation gap report.

Boundary checks, exact presentation, interval arithmetic and the
group rollup live here so the report module stays loading and
assembly only. Percentages are exact fractions rounded half away
from zero only for reporting; booked, maintenance and transfer
intervals merge and subtract in priority order so exposure splits
exactly. Group gaps sum per-asset shortfalls without netting
surpluses.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import RENTABLE as RENTABLE
from kitward.scoped_trend_support import merged_intervals as merged
from kitward.trend_support import Instant as Instant
from kitward.trend_support import ceil_fraction as ceil  # noqa: F401  (re-exported)
from kitward.trend_support import interval_seconds, subtract_intervals
from kitward.trend_support import rounded as rounded

Interval = tuple[datetime, datetime]

seconds = interval_seconds

DAY_SECONDS, MAX_LIMIT, MIN_EXPOSURE_DAYS = 86_400, 1000, 7
BANDS = ("exceeding", "near", "below", "idle", "insufficient_data")


def percent(part: Fraction, whole: Fraction) -> float | None:
    return None if whole <= 0 else rounded(part * 100 / whole)


def subtract(intervals: list[Interval], blockers: list[Interval]) -> list[Interval]:
    """The parts of the merged ``intervals`` not covered by ``blockers``."""
    return subtract_intervals(merged(intervals), blockers)


def rollup(entries: list[dict[str, Any]]) -> dict[str, Any]:
    def total(key: str) -> int:
        return sum(int(e[key]) for e in entries)

    exposure, booked = total("exposure_seconds"), total("booked_seconds")
    return {
        "asset_count": len(entries),
        "exposure_seconds": exposure,
        "booked_seconds": booked,
        "maintenance_seconds": total("maintenance_seconds"),
        "transfer_seconds": total("transfer_seconds"),
        "idle_seconds": total("idle_seconds"),
        "utilisation_percent": percent(Fraction(booked), Fraction(exposure)),
        "target_booked_seconds": total("target_booked_seconds"),
        # Per-asset shortfalls summed without netting surpluses.
        "gap_seconds": total("gap_seconds"),
        "surplus_seconds": total("surplus_seconds"),
        "gap_asset_count": sum(1 for e in entries if int(e["gap_seconds"]) > 0),
        "lost_revenue_estimate_cents": total("lost_revenue_estimate_cents"),
        "revenue_cents": total("revenue_cents"),
        "potential_revenue_cents": total("potential_revenue_cents"),
        "bands": {band: sum(1 for e in entries if e["band"] == band) for band in BANDS},
    }
