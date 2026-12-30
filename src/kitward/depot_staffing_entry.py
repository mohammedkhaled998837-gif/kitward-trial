"""Per-depot staffing entry shaping.

One depot's demand, headcount and window figures turned into the
ranked report row: required and recommended staff, capacity and
utilisation, peak-day and peak-hour staffing, the band judgement
and the deterministic reason flags. Demand loading and validation
live in ``depot_staffing_demand``; report assembly in
``depot_staffing``.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.depot_staffing_demand import Demand
from kitward.depot_staffing_demand import ceil as _ceil
from kitward.depot_staffing_demand import peak as _peak
from kitward.trend_support import rounded as _two_decimals

__all__ = ["row"]


def row(
    depot: dict[str, Any],
    demand: Demand,
    handling: Mapping[str, int],
    staff: int | None,
    window_days: Fraction,
    shift_minutes: int,
    target_percent: int,
) -> dict[str, Any]:
    demand_minutes = demand.demand_minutes(handling)
    per_person = window_days * shift_minutes * Fraction(target_percent, 100)
    required = Fraction(demand_minutes) / per_person if per_person > 0 else Fraction(0)
    peak_date, peak_day_minutes = _peak(demand.by_date)
    peak_hour, peak_hour_minutes = _peak(demand.by_hour)
    peak_day_required = Fraction(peak_day_minutes, shift_minutes) / Fraction(target_percent, 100)
    peak_hour_required = Fraction(peak_hour_minutes, 60) / Fraction(target_percent, 100)
    capacity = Fraction(staff) * window_days * shift_minutes if staff is not None else None
    utilisation = (
        Fraction(demand_minutes) / capacity * 100 if capacity is not None and capacity > 0 else None
    )
    recommended = _ceil(required)
    shortfall = max(0, recommended - staff) if staff is not None else None
    band = (
        "unrated"
        if staff is None
        else "idle"
        if demand_minutes == 0
        else "unstaffed"
        if staff == 0
        else "overloaded"
        if utilisation is not None and utilisation > 100
        else "stretched"
        if utilisation is not None and utilisation > target_percent
        else "balanced"
        if utilisation is not None and utilisation >= 50
        else "slack"
    )
    peak_double = peak_day_minutes > 0 and Fraction(peak_day_minutes) * window_days > (
        2 * demand_minutes
    )
    flags = (
        (not depot["active"], "inactive"),
        (staff is None, "staff_unknown"),
        (demand_minutes == 0, "no_demand"),
        (staff == 0 and demand_minutes > 0, "no_staff_on_duty"),
        (shortfall is not None and shortfall > 0, "below_recommended"),
        (utilisation is not None and utilisation > 100, "demand_exceeds_capacity"),
        (peak_double, "peak_day_double_average"),
        (
            staff is not None and _ceil(peak_day_required) > staff and demand_minutes > 0,
            "peak_day_above_staff",
        ),
        (
            staff is not None and _ceil(peak_hour_required) > staff and demand_minutes > 0,
            "peak_hour_above_staff",
        ),
    )
    entry: dict[str, Any] = {
        "depot_code": depot["depot_code"],
        "name": depot["name"],
        "active": bool(depot["active"]),
        "rank": None,
        "band": band,
        "staff": staff,
        "recommended_staff": recommended,
        "shortfall_staff": shortfall,
        "required_fte": _two_decimals(required),
        "demand_minutes": demand_minutes,
        "demand_hours": _two_decimals(Fraction(demand_minutes, 60)),
        "counter_movements": sum(demand.counts.values()),
        "demand_minutes_per_day": _two_decimals(Fraction(demand_minutes) / window_days),
        "capacity_minutes": _two_decimals(capacity) if capacity is not None else None,
        "utilisation_percent": _two_decimals(utilisation) if utilisation is not None else None,
        "headroom_minutes_at_target": (
            _two_decimals(capacity * Fraction(target_percent, 100) - demand_minutes)
            if capacity is not None
            else None
        ),
        "peak_date": peak_date,
        "peak_day_demand_minutes": peak_day_minutes,
        "peak_day_required_staff": _ceil(peak_day_required),
        "peak_hour": f"{peak_hour}:00:00Z" if peak_hour is not None else None,
        "peak_hour_demand_minutes": peak_hour_minutes,
        "peak_hour_required_staff": _ceil(peak_hour_required),
        "active_days": len(demand.by_date),
    }
    entry.update(demand.counts)
    entry["reasons"] = [name for flagged, name in flags if flagged]
    return entry
