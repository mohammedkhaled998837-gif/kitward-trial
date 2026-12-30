"""Weekly booked-utilization trend per category, with idle assets.

The trend answers a fleet-shape question: is each category being hired
more or less as the weeks pass, and which rentable assets earned no
(or almost no) booked time across the whole window? It is read-only
and every figure can be checked by hand from the weekly table.

Weeks are complete calendar weeks in UTC, Monday 00:00 to the next
Monday 00:00, half-open. ``as_of`` is floored to the Monday of its own
week and that Monday ends the window, so the partial current week
never dilutes the last row; ``weeks`` complete weeks precede it,
oldest first.

Booked time is the merged overlap of ``confirmed`` and ``fulfilled``
reservation lines with each week. Drafts, cancellations and expiries
never held an asset, so they contribute nothing. Overlapping lines on
one asset — which the booking rules should prevent — are merged
before counting, so no asset can contribute more than a week of
booked seconds to a week and utilization never exceeds 100 percent.
A hire straddling a week boundary contributes its clipped part to
each week; a hire that only touches a week at an endpoint counts in
neither. ``reservation_lines`` counts the lines overlapping the week
as recorded, even where their seconds merge.

The denominator is the current rentable fleet of the category —
assets whose status is ``available`` or ``maintenance`` — times the
seconds in a week. Retired and lost assets are reported as excluded
and their historical bookings leave both sides of the fraction. The
register keeps no status history, so an asset retired last week is
absent from every week of the trend and an asset bought yesterday is
present in all of them: the trend describes today's fleet against
its recorded bookings, not the fleet as it stood each week. A
category with no rentable assets reports ``None`` percentages rather
than a fabricated zero.

Change is stated in percentage points, exactly: each week's
``delta_percentage_points`` is its utilization minus the previous
week's, the category ``change_percentage_points`` is last week minus
first, and ``slope_percentage_points_per_week`` is the least-squares
slope of the weekly percentages (zero for a single week, which has
no slope). Percentages and point changes are rounded half-up to two
decimals only for reporting; seconds are exact integers.

Idle assets are rentable assets whose booked share of the whole
window is at or below ``idle_threshold_percent`` (zero by default:
no booked time at all). Each names its category, depot, status,
exact booked seconds and share, and the end of its last booked
stretch inside the window, so a manager can tell a forgotten asset
from one that merely had a quiet month. Maintenance and transfers
are not booked time and do not rescue an asset from the idle list;
an asset in the workshop all window is idle for hiring purposes,
and its status says why.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_utilization_trend_cohort import booked_seconds as _booked_seconds
from kitward.asset_utilization_trend_cohort import load as _load
from kitward.asset_utilization_trend_support import RENTABLE as _RENTABLE
from kitward.asset_utilization_trend_support import SECONDS_PER_WEEK as _SECONDS_PER_WEEK
from kitward.asset_utilization_trend_support import WEEK as _WEEK
from kitward.asset_utilization_trend_support import Instant
from kitward.asset_utilization_trend_support import direction as _direction
from kitward.asset_utilization_trend_support import instant as _instant
from kitward.asset_utilization_trend_support import percent as _percent
from kitward.errors import ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.trend_support import rounded_places as _rounded
from kitward.trend_support import slope_values as _slope
from kitward.validation import require_int

__all__ = ["Instant", "utilization_trend", "utilization_trend_rows"]


def utilization_trend(
    store: Store,
    *,
    as_of: Instant | None = None,
    weeks: int = 8,
    category_code: str | None = None,
    idle_threshold_percent: int = 0,
) -> dict[str, Any]:
    """Weekly booked utilization per category over complete weeks.

    ``weeks`` (1 to 52) complete UTC weeks end at the Monday of the
    ``as_of`` week. ``category_code`` narrows the report to one
    registered category; every other category still appears, even
    with no rentable fleet, so a missing row never has to be guessed
    at. ``idle_threshold_percent`` (0 to 100) is the booked share of
    the whole window at or below which a rentable asset is listed as
    idle. See the module docstring for the booked-time, denominator
    and idle definitions.
    """
    week_count = require_int(weeks, field="weeks", minimum=1, maximum=52)
    threshold = require_int(
        idle_threshold_percent, field="idle_threshold_percent", minimum=0, maximum=100
    )
    anchor = _instant(as_of, field="as_of") if as_of is not None else utc_now()
    try:
        window_end = (anchor - timedelta(days=anchor.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        window_start = window_end - week_count * _WEEK
    except OverflowError as exc:
        raise ValidationError(
            "as_of is too early for the requested weeks", code="bad_time"
        ) from exc
    week_starts = [window_start + index * _WEEK for index in range(week_count)]
    window_seconds = week_count * _SECONDS_PER_WEEK

    cohort = _load(store, category_code, window_start, window_end)
    categories = cohort.categories
    assets = cohort.assets
    rentable = cohort.rentable
    merged = cohort.merged
    raw_lines = cohort.raw_lines

    report_categories: list[dict[str, Any]] = []
    idle_assets: list[dict[str, Any]] = []
    total_booked = 0
    total_capacity = 0
    for category in categories:
        category_id = int(category["id"])
        fleet = [asset for asset in rentable if int(asset["category_id"]) == category_id]
        excluded = sum(
            1
            for asset in assets
            if int(asset["category_id"]) == category_id and asset["status"] not in _RENTABLE
        )
        capacity = len(fleet) * _SECONDS_PER_WEEK
        week_rows: list[dict[str, Any]] = []
        percents: list[Fraction] = []
        previous: Fraction | None = None
        category_booked = 0
        for week_start in week_starts:
            week_end = week_start + _WEEK
            booked = 0
            active = 0
            lines = 0
            for asset in fleet:
                asset_id = int(asset["asset_id"])
                seconds = _booked_seconds(merged, asset_id, week_start, week_end)
                booked += seconds
                if seconds:
                    active += 1
                lines += sum(
                    1
                    for line_start, line_end in raw_lines.get(asset_id, [])
                    if line_start < week_end and line_end > week_start
                )
            percent = _percent(booked, capacity)
            if percent is not None:
                percents.append(percent)
            delta = percent - previous if percent is not None and previous is not None else None
            week_rows.append(
                {
                    "week_start": format_instant(week_start),
                    "week_end": format_instant(week_end),
                    "booked_seconds": booked,
                    "capacity_seconds": capacity,
                    "utilization_percent": _rounded(percent) if percent is not None else None,
                    "delta_percentage_points": _rounded(delta) if delta is not None else None,
                    "direction": _direction(delta),
                    "active_assets": active,
                    "reservation_lines": lines,
                }
            )
            previous = percent
            category_booked += booked
        category_capacity = capacity * week_count
        total_booked += category_booked
        total_capacity += category_capacity
        overall = _percent(category_booked, category_capacity)
        change = percents[-1] - percents[0] if percents else None
        peak_index = max(range(len(percents)), key=lambda i: percents[i]) if percents else None
        trough_index = min(range(len(percents)), key=lambda i: percents[i]) if percents else None

        category_idle = 0
        for asset in fleet:
            asset_id = int(asset["asset_id"])
            booked = _booked_seconds(merged, asset_id, window_start, window_end)
            share = Fraction(booked * 100, window_seconds)
            if share <= threshold:
                category_idle += 1
                stretches = merged.get(asset_id, [])
                idle_assets.append(
                    {
                        "asset_code": asset["asset_code"],
                        "asset_name": asset["asset_name"],
                        "category_code": category["code"],
                        "depot_code": asset["depot_code"],
                        "status": asset["status"],
                        "booked_seconds": booked,
                        "window_seconds": window_seconds,
                        "utilization_percent": _rounded(share),
                        "last_booked_end": (
                            format_instant(stretches[-1][1]) if stretches else None
                        ),
                    }
                )
        report_categories.append(
            {
                "category_code": category["code"],
                "category_name": category["name"],
                "fleet_size": len(fleet),
                "excluded_assets": excluded,
                "booked_seconds": category_booked,
                "capacity_seconds": category_capacity,
                "utilization_percent": _rounded(overall) if overall is not None else None,
                "first_week_percent": _rounded(percents[0]) if percents else None,
                "last_week_percent": _rounded(percents[-1]) if percents else None,
                "change_percentage_points": _rounded(change) if change is not None else None,
                "direction": _direction(change),
                "slope_percentage_points_per_week": (
                    _rounded(_slope(percents)) if percents else None
                ),
                "peak_week_start": (
                    format_instant(week_starts[peak_index]) if peak_index is not None else None
                ),
                "trough_week_start": (
                    format_instant(week_starts[trough_index]) if trough_index is not None else None
                ),
                "idle_assets": category_idle,
                "weeks": week_rows,
            }
        )

    idle_assets.sort(key=lambda row: (row["utilization_percent"], row["asset_code"]))
    overall = _percent(total_booked, total_capacity)
    return {
        "as_of": format_instant(anchor),
        "window_start": format_instant(window_start),
        "window_end": format_instant(window_end),
        "weeks": week_count,
        "idle_threshold_percent": threshold,
        "categories": report_categories,
        "idle_assets": idle_assets,
        "totals": {
            "fleet_size": len(rentable),
            "booked_seconds": total_booked,
            "capacity_seconds": total_capacity,
            "utilization_percent": _rounded(overall) if overall is not None else None,
            "idle_asset_count": len(idle_assets),
        },
    }


def utilization_trend_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a trend to one row per category-week for CSV or table.

    A mapping that did not come from :func:`utilization_trend` is
    refused rather than guessed at.
    """
    categories = report.get("categories") if isinstance(report, Mapping) else None
    if not isinstance(categories, list):
        raise ValidationError("report must come from utilization_trend", code="bad_report")
    keys = (
        "week_start",
        "week_end",
        "booked_seconds",
        "capacity_seconds",
        "utilization_percent",
        "delta_percentage_points",
        "direction",
        "active_assets",
        "reservation_lines",
    )
    rows: list[dict[str, Any]] = []
    for category in categories:
        if not isinstance(category, Mapping) or "category_code" not in category:
            raise ValidationError("report must come from utilization_trend", code="bad_report")
        weeks = category.get("weeks")
        if not isinstance(weeks, list):
            raise ValidationError("report must come from utilization_trend", code="bad_report")
        for week in weeks:
            if not isinstance(week, Mapping) or any(key not in week for key in keys):
                raise ValidationError("report must come from utilization_trend", code="bad_report")
            rows.append(
                {"category_code": category["category_code"], **{key: week[key] for key in keys}}
            )
    return rows
