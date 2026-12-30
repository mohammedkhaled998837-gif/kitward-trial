"""Shaping one asset's monthly utilisation entry.

Exposure runs from the later of window start and registration; each
asset-month splits exactly into booked, maintenance, transfer and
idle seconds with overlaps attributed booked, then maintenance, then
transfer. Change, slope, momentum, band and reasons read the exact
percentages; rounding is reporting only. The report module stays
validation, cohort loading and assembly only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_utilization_trend2_reading import sums as _sums
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import Interval
from kitward.trend_support import clipped_intervals as _clipped
from kitward.trend_support import interval_seconds as _seconds
from kitward.trend_support import merged_intervals as _merged
from kitward.trend_support import rounded as _rounded
from kitward.trend_support import series_slope as _slope
from kitward.trend_support import shown_percent as _shown
from kitward.trend_support import subtract_intervals as _subtract
from kitward.trend_support import utilization_band as _band
from kitward.trend_support import utilization_percent as _percent

_DAY_SECONDS = 86_400
_RENTABLE = ("available", "maintenance")


def asset_entry(
    asset: dict[str, Any],
    months: list[tuple[str, datetime, datetime, bool]],
    start: datetime,
    end: datetime,
    booked_raw: list[Interval],
    maintenance: list[Interval],
    transfers: list[Interval],
    scheduled: int,
    planned: int,
) -> tuple[dict[str, Any], Fraction | None] | None:
    """One asset's entry beside its exact overall percent; ``None`` if not yet in service."""
    created = parse_instant(str(asset["created_at"]))
    if created >= end:
        return None
    rentable = asset["status"] in _RENTABLE
    exposure_start = max(start, created)
    booked = _merged(booked_raw)
    month_rows: list[dict[str, Any]] = []
    percents: list[tuple[int, Fraction]] = []
    totals = {"exposure": 0, "booked": 0, "maintenance": 0, "transfer": 0, "idle": 0}
    previous: Fraction | None = None
    for index, (label, segment_start, segment_end, complete) in enumerate(months):
        span_start = max(segment_start, exposure_start)
        exposure = max(0, int((segment_end - span_start).total_seconds()))

        def pieces(
            source: list[Interval],
            blockers: list[Interval],
            *,
            span: Interval = (span_start, segment_end),
            exposed: int = exposure,
        ) -> list[Interval]:
            if not exposed:
                return []
            return _subtract(_clipped(source, span[0], span[1]), blockers)

        booked_pieces = pieces(booked, [])
        maintenance_pieces = pieces(maintenance, booked_pieces)
        transfer_pieces = pieces(transfers, _merged(booked_pieces + maintenance_pieces))
        split = {"exposure": exposure, "booked": _seconds(booked_pieces)}
        split.update(maintenance=_seconds(maintenance_pieces))
        split.update(transfer=_seconds(transfer_pieces))
        split["idle"] = exposure - split["booked"] - split["maintenance"] - split["transfer"]
        totals = {key: totals[key] + value for key, value in split.items()}
        percent = _percent(split["booked"], exposure)
        if percent is not None:
            percents.append((index, percent))
        delta = percent - previous if percent is not None and previous is not None else None
        if percent is not None:
            previous = percent
        lines = sum(1 for s, e in booked_raw if exposure and s < segment_end and e > span_start)
        month: dict[str, Any] = {"month": label}
        month.update(segment_start=format_instant(segment_start))
        month.update(segment_end=format_instant(segment_end), complete=complete)
        month.update({f"{key}_seconds": value for key, value in split.items()})
        month.update(utilization_percent=_shown(percent))
        month.update(delta_percentage_points=_shown(delta), reservation_lines=lines)
        month_rows.append(month)
    overall = _percent(totals["booked"], totals["exposure"])
    slope = _slope(percents)
    if slope is None:
        direction = "insufficient_data"
    elif slope > Fraction(1, 2):
        direction = "improving"
    elif slope < Fraction(-1, 2):
        direction = "declining"
    else:
        direction = "stable"
    rows = month_rows
    half = len(percents) // 2
    momentum: Fraction | None = None
    if half:
        cut = percents[half - 1][0] + 1
        halves = (_sums(rows[:cut]), _sums(rows[cut:]))
        parts = [_percent(s["booked_seconds"], s["exposure_seconds"]) for s in halves]
        if parts[0] is not None and parts[1] is not None:
            momentum = parts[1] - parts[0]
    active_months = sum(1 for row in rows if row["booked_seconds"] > 0)
    idle_months = sum(r["exposure_seconds"] > 0 and not r["booked_seconds"] for r in rows)
    streak = longest = 0
    for row in rows:
        streak = streak + 1 if row["exposure_seconds"] > 0 and row["booked_seconds"] == 0 else 0
        longest = max(longest, streak)
    reasons = [
        name
        for name, applies in (
            ("never_booked", totals["exposure"] > 0 and totals["booked"] == 0),
            ("declining", direction == "declining"),
            ("mostly_idle", bool(idle_months) and idle_months * 2 >= len(percents)),
            ("maintenance_heavy", totals["maintenance"] > totals["booked"]),
            ("registered_mid_window", created > start),
        )
        if applies
    ]
    peak = max(percents, key=lambda item: item[1]) if percents else None
    trough = min(percents, key=lambda item: item[1]) if percents else None
    entry: dict[str, Any] = {"asset_code": asset["code"], "asset_name": asset["name"]}
    entry.update(depot_code=asset["depot_code"], category_code=asset["category_code"])
    entry.update(status=asset["status"], rentable=rentable)
    entry.update({f"{key}_seconds": value for key, value in totals.items()})
    entry.update(booked_days=_rounded(Fraction(totals["booked"], _DAY_SECONDS)))
    entry.update(utilization_percent=_shown(overall))
    entry.update(first_month_percent=_shown(percents[0][1]) if percents else None)
    entry.update(last_month_percent=_shown(percents[-1][1]) if percents else None)
    change = _shown(percents[-1][1] - percents[0][1]) if len(percents) > 1 else None
    entry.update(change_percentage_points=change)
    entry.update(slope_percentage_points_per_month=_shown(slope))
    entry.update(momentum_percentage_points=_shown(momentum), direction=direction)
    entry.update(band=_band(overall, totals["booked"]))
    entry.update(peak_month=months[peak[0]][0] if peak else None)
    entry.update(trough_month=months[trough[0]][0] if trough else None)
    entry.update(active_months=active_months, idle_months=idle_months)
    entry.update(longest_idle_streak_months=longest)
    entry.update(scheduled_maintenance_orders=scheduled)
    entry.update(planned_transfers=planned)
    entry.update(reasons=reasons, months=month_rows)
    return entry, overall
