"""Weekly accumulation and row rendering for the occupancy forecast.

Split from kitward.occupancy_forecast at the week seam: exact
rounding, interval merging and peak concurrency, the per-cell week
accumulator, and the rendered week row. The forecast itself --
selecting cells, loading booked and maintenance time, and rolling
cells up by depot and category -- stays in the parent module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import WEEK as _WEEK
from kitward.timeparse import format_instant
from kitward.trend_support import merged_seconds as _merged_seconds
from kitward.trend_support import peak_concurrent as _peak_concurrent
from kitward.trend_support import percent as _percent
from kitward.trend_support import rounded_places as _rounded

_SECONDS_PER_DAY = 24 * 60 * 60
_SECONDS_PER_WEEK = 7 * _SECONDS_PER_DAY

Interval = tuple[datetime, datetime]


def _days(seconds: int) -> float:
    return _rounded(Fraction(seconds, _SECONDS_PER_DAY), "0.0001")


def _status(occupied_seconds: int, fleet_size: int, peak_booked: int) -> str:
    capacity = fleet_size * _SECONDS_PER_WEEK
    if peak_booked > fleet_size or occupied_seconds > capacity:
        return "overbooked"
    if capacity > 0 and occupied_seconds * 100 >= 95 * capacity:
        return "full"
    if capacity > 0 and occupied_seconds * 100 >= 85 * capacity:
        return "tight"
    return "ok"


@dataclass(slots=True)
class _Week:
    """Accumulator for one cell in one horizon week."""

    reservation_lines: int = 0
    booked_seconds: int = 0
    maintenance_orders: int = 0
    maintenance_seconds: int = 0
    asset_intervals: dict[int, list[Interval]] = field(default_factory=dict)
    line_intervals: list[Interval] = field(default_factory=list)

    def occupied_seconds(self) -> int:
        return sum(_merged_seconds(intervals) for intervals in self.asset_intervals.values())


def _add_interval(
    weeks: list[_Week],
    horizon_start: datetime,
    asset_id: int,
    start: datetime,
    end: datetime,
    *,
    maintenance: bool,
) -> list[tuple[int, Interval]]:
    """Split one clipped interval across its weeks; return the pieces."""
    pieces: list[tuple[int, Interval]] = []
    first = (start - horizon_start).days // 7
    last = (end - timedelta(seconds=1) - horizon_start).days // 7
    for index in range(first, last + 1):
        week_start = horizon_start + index * _WEEK
        overlap = (max(start, week_start), min(end, week_start + _WEEK))
        seconds = int((overlap[1] - overlap[0]).total_seconds())
        if seconds <= 0:
            continue
        week = weeks[index]
        week.asset_intervals.setdefault(asset_id, []).append(overlap)
        if maintenance:
            week.maintenance_orders += 1
            week.maintenance_seconds += seconds
        else:
            week.reservation_lines += 1
            week.booked_seconds += seconds
            week.line_intervals.append(overlap)
        pieces.append((index, overlap))
    return pieces


def _week_row(week: _Week, week_start: datetime, fleet_size: int) -> tuple[dict[str, Any], int]:
    occupied = week.occupied_seconds()
    capacity = fleet_size * _SECONDS_PER_WEEK
    peak = _peak_concurrent(week.line_intervals)
    average = _rounded(Fraction(week.booked_seconds, _SECONDS_PER_WEEK), "0.0001")
    peak_percent = _percent(peak, fleet_size)
    row = {
        "week_start": format_instant(week_start),
        "week_end": format_instant(week_start + _WEEK),
        "reservation_lines": week.reservation_lines,
        "booked_seconds": week.booked_seconds,
        "booked_asset_days": _days(week.booked_seconds),
        "average_assets_booked": average,
        "booked_percent": _percent(week.booked_seconds, capacity),
        "maintenance_orders": week.maintenance_orders,
        "maintenance_seconds": week.maintenance_seconds,
        "maintenance_asset_days": _days(week.maintenance_seconds),
        "occupied_seconds": occupied,
        "occupied_asset_days": _days(occupied),
        "overlap_seconds": week.booked_seconds + week.maintenance_seconds - occupied,
        "occupancy_percent": _percent(occupied, capacity),
        "free_asset_days": _days(capacity - occupied),
        "peak_concurrent_booked": peak,
        "peak_booked_percent": peak_percent,
        "status": _status(occupied, fleet_size, peak),
    }
    return row, occupied
