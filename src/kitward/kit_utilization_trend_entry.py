"""Per-kit weekly utilization entry shaping.

One kit's week rows and trend summary, built from the components,
merged booked stretches and raw reservation lines the report module
has already loaded. Whole-kit seconds intersect every component's
stretches, any-component seconds union them, and partial is the
difference, so the three partition each week exactly. Percentages
are exact rationals rounded half-up only for reporting.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.kit_utilization_trend_support import SECONDS_PER_WEEK as _SECONDS_PER_WEEK
from kitward.kit_utilization_trend_support import UNRENTABLE as _UNRENTABLE
from kitward.kit_utilization_trend_support import WEEK as _WEEK
from kitward.kit_utilization_trend_support import clip as _clip
from kitward.kit_utilization_trend_support import direction as _direction
from kitward.kit_utilization_trend_support import intersect as _intersect
from kitward.kit_utilization_trend_support import merge as _merge
from kitward.kit_utilization_trend_support import present as _present
from kitward.kit_utilization_trend_support import seconds as _seconds
from kitward.kit_utilization_trend_support import slope as _slope
from kitward.timeparse import format_instant
from kitward.trend_support import exact_percent as _percent

__all__ = ["kit_entry"]


def kit_entry(
    kit: dict[str, Any],
    components: list[dict[str, Any]],
    booked: dict[int, list[tuple[datetime, datetime]]],
    raw_lines: list[tuple[int, int, datetime, datetime]],
    week_starts: list[datetime],
) -> dict[str, Any]:
    count = len(components)
    component_ids = {int(component["asset_id"]) for component in components}
    week_rows: list[dict[str, Any]] = []
    percents: list[Fraction] = []
    whole_percents: list[Fraction] = []
    previous: Fraction | None = None
    for week_start in week_starts:
        week_end = week_start + _WEEK
        stretches_by_asset = [
            _clip(booked.get(int(component["asset_id"]), []), week_start, week_end)
            for component in components
        ]
        component_booked = sum(_seconds(stretches) for stretches in stretches_by_asset)
        capacity = count * _SECONDS_PER_WEEK
        if count:
            whole_stretches = stretches_by_asset[0]
            for stretches in stretches_by_asset[1:]:
                whole_stretches = _intersect(whole_stretches, stretches)
            whole_seconds = _seconds(whole_stretches)
            any_seconds = _seconds(
                _merge([s for stretches in stretches_by_asset for s in stretches])
            )
        else:
            whole_seconds = 0
            any_seconds = 0
        partial_seconds = any_seconds - whole_seconds
        idle_seconds = _SECONDS_PER_WEEK - any_seconds
        percent = _percent(component_booked, capacity) if count else None
        whole_percent = _percent(whole_seconds, _SECONDS_PER_WEEK) if count else None
        if percent is not None and whole_percent is not None:
            percents.append(percent)
            whole_percents.append(whole_percent)
        delta = percent - previous if percent is not None and previous is not None else None
        previous = percent

        reservations: dict[int, set[int]] = {}
        lines = 0
        for reservation_id, asset_id, line_start, line_end in raw_lines:
            if asset_id in component_ids and line_start < week_end and line_end > week_start:
                lines += 1
                reservations.setdefault(reservation_id, set()).add(asset_id)
        whole_reservations = sum(1 for p in reservations.values() if p == component_ids)
        partial_reservations = (
            sum(1 for p in reservations.values() if p and p != component_ids)
            if component_ids
            else 0
        )

        week_rows.append(
            {
                "week_start": format_instant(week_start),
                "week_end": format_instant(week_end),
                "component_booked_seconds": component_booked,
                "component_capacity_seconds": capacity,
                "utilization_percent": _present(percent),
                "delta_percentage_points": _present(delta),
                "direction": _direction(delta),
                "whole_kit_seconds": whole_seconds,
                "whole_kit_percent": _present(whole_percent),
                "any_component_seconds": any_seconds,
                "partial_seconds": partial_seconds,
                "idle_seconds": idle_seconds,
                "active_components": sum(1 for s in stretches_by_asset if s),
                "reservation_lines": lines,
                "whole_kit_reservations": whole_reservations,
                "partial_reservations": partial_reservations,
            }
        )

    def row_total(key: str) -> int:
        return sum(int(row[key]) for row in week_rows)

    total_booked, total_capacity = (
        row_total("component_booked_seconds"),
        row_total("component_capacity_seconds"),
    )
    total_whole, total_partial = row_total("whole_kit_seconds"), row_total("partial_seconds")
    total_any = row_total("any_component_seconds")
    slope = _slope(percents)
    whole_slope = _slope(whole_percents)
    change = percents[-1] - percents[0] if len(percents) >= 2 else None
    whole_change = whole_percents[-1] - whole_percents[0] if len(whole_percents) >= 2 else None
    band = "insufficient_data" if slope is None else "stable"
    if slope is not None and abs(slope) >= 1:
        band = "improving" if slope > 0 else "declining"
    peak = max(range(len(percents)), key=lambda i: percents[i], default=None)
    trough = min(range(len(percents)), key=lambda i: percents[i], default=None)
    idle_weeks = [row["any_component_seconds"] == 0 for row in week_rows]
    longest_idle = current_idle = 0
    for idle in idle_weeks:
        current_idle = current_idle + 1 if idle else 0
        longest_idle = max(longest_idle, current_idle)
    has_unrentable = any(component["status"] in _UNRENTABLE for component in components)
    checks = [
        ("empty", count == 0),
        ("declining", band == "declining"),
        ("idle_latest_week", bool(count and week_rows[-1]["any_component_seconds"] == 0)),
        ("never_whole", bool(count and total_whole == 0 and total_any > 0)),
        ("mostly_partial", total_partial > total_whole and total_any > 0),
        ("unrentable_component", has_unrentable),
    ]
    reasons = [name for name, applies in checks if applies]
    return {
        "kit_code": kit["code"],
        "kit_name": kit["name"],
        "rank": None,
        "component_count": count,
        "empty": count == 0,
        "has_unrentable_component": has_unrentable,
        "component_booked_seconds": total_booked,
        "component_capacity_seconds": total_capacity,
        "utilization_percent": _present(_percent(total_booked, total_capacity)),
        "whole_kit_seconds": total_whole,
        "whole_kit_percent": (
            _present(_percent(total_whole, len(week_rows) * _SECONDS_PER_WEEK)) if count else None
        ),
        "any_component_seconds": total_any,
        "partial_seconds": total_partial,
        "idle_seconds": row_total("idle_seconds"),
        "first_week_percent": _present(percents[0]) if percents else None,
        "last_week_percent": _present(percents[-1]) if percents else None,
        "change_percentage_points": _present(change),
        "direction": _direction(change),
        "slope_percentage_points_per_week": _present(slope),
        "whole_kit_change_percentage_points": _present(whole_change),
        "whole_kit_slope_percentage_points_per_week": _present(whole_slope),
        "trend": band,
        "peak_week_start": format_instant(week_starts[peak]) if peak is not None else None,
        "trough_week_start": format_instant(week_starts[trough]) if trough is not None else None,
        "active_weeks": sum(1 for row in week_rows if row["any_component_seconds"] > 0),
        "idle_weeks": sum(idle_weeks),
        "longest_idle_streak_weeks": longest_idle,
        "current_idle_streak_weeks": current_idle,
        "whole_kit_reservations": row_total("whole_kit_reservations"),
        "partial_reservations": row_total("partial_reservations"),
        "reasons": reasons,
        "weeks": week_rows,
        "_slope": slope,
        "_utilization": _percent(total_booked, total_capacity) if count else None,
    }
