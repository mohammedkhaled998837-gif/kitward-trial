"""Per-kit utilization entry shaping.

One kit's window figures, built from the components, merged booked
stretches, line counts and reservation membership the report module
has already loaded. Whole-kit seconds intersect every component's
stretches, any-component seconds union them, and partial is the
difference, so whole plus partial plus idle partitions the window
exactly; an empty kit reports zero seconds and ``None`` percentages
rather than a fabricated rate. Percentages are exact rationals
rounded half-up only for reporting.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.kit_utilization_support import UNRENTABLE as _UNRENTABLE
from kitward.kit_utilization_support import intersect as _intersect
from kitward.kit_utilization_support import merge as _merge
from kitward.kit_utilization_support import peak as _peak
from kitward.kit_utilization_support import present as _present
from kitward.kit_utilization_support import seconds as _seconds
from kitward.timeparse import format_instant
from kitward.trend_support import exact_percent as _percent

__all__ = ["kit_entry"]


def kit_entry(
    kit: dict[str, Any],
    components: list[dict[str, Any]],
    booked: dict[int, list[tuple[datetime, datetime]]],
    line_counts: dict[int, int],
    reservations: dict[int, set[int]],
    window_seconds: int,
) -> dict[str, Any]:
    component_rows: list[dict[str, Any]] = []
    stretches_by_asset: list[list[tuple[datetime, datetime]]] = []
    for component in components:
        asset_id = int(component["asset_id"])
        stretches = booked.get(asset_id, [])
        stretches_by_asset.append(stretches)
        seconds = _seconds(stretches)
        component_rows.append(
            {
                "asset_code": component["asset_code"],
                "asset_name": component["asset_name"],
                "category_code": component["category_code"],
                "depot_code": component["depot_code"],
                "status": component["status"],
                "daily_rate_cents": component["daily_rate_cents"],
                "booked_seconds": seconds,
                "utilization_percent": _present(_percent(seconds, window_seconds)),
                "reservation_lines": line_counts.get(asset_id, 0),
                "last_booked_end": format_instant(stretches[-1][1]) if stretches else None,
            }
        )
    count = len(components)
    component_booked = sum(int(row["booked_seconds"]) for row in component_rows)
    capacity = count * window_seconds
    if count:
        whole_stretches = stretches_by_asset[0]
        for stretches in stretches_by_asset[1:]:
            whole_stretches = _intersect(whole_stretches, stretches)
        whole_seconds = _seconds(whole_stretches)
        any_seconds = _seconds(_merge([s for stretches in stretches_by_asset for s in stretches]))
    else:
        whole_seconds = 0
        any_seconds = 0
    partial_seconds = any_seconds - whole_seconds
    idle_seconds = window_seconds - any_seconds

    component_ids = {int(component["asset_id"]) for component in components}
    whole_reservations = 0
    partial_reservations = 0
    if component_ids:
        for line_assets in reservations.values():
            present = line_assets & component_ids
            if present == component_ids:
                whole_reservations += 1
            elif present:
                partial_reservations += 1

    booked_values = [int(row["booked_seconds"]) for row in component_rows]
    least = (
        [row["asset_code"] for row in component_rows if row["booked_seconds"] == min(booked_values)]
        if booked_values
        else []
    )
    most = (
        [row["asset_code"] for row in component_rows if row["booked_seconds"] == max(booked_values)]
        if booked_values
        else []
    )
    utilization = _percent(component_booked, capacity) if count else None
    return {
        "kit_code": kit["code"],
        "kit_name": kit["name"],
        "rank": None,
        "component_count": count,
        "empty": count == 0,
        "has_unrentable_component": any(
            component["status"] in _UNRENTABLE for component in components
        ),
        "component_booked_seconds": component_booked,
        "component_capacity_seconds": capacity,
        "utilization_percent": _present(utilization),
        "whole_kit_seconds": whole_seconds,
        "whole_kit_percent": _present(_percent(whole_seconds, window_seconds)) if count else None,
        "any_component_seconds": any_seconds,
        "any_component_percent": (
            _present(_percent(any_seconds, window_seconds)) if count else None
        ),
        "partial_seconds": partial_seconds,
        "partial_percent": _present(_percent(partial_seconds, window_seconds)) if count else None,
        "idle_seconds": idle_seconds,
        "idle_percent": _present(_percent(idle_seconds, window_seconds)) if count else None,
        "peak_concurrent_components": _peak(stretches_by_asset),
        "whole_kit_reservations": whole_reservations,
        "partial_reservations": partial_reservations,
        "least_booked_components": least,
        "most_booked_components": most,
        "components": component_rows,
        "_utilization": utilization,
        "_whole": _percent(whole_seconds, window_seconds) if count else None,
    }
