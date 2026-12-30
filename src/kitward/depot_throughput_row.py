"""Depot throughput row shaping: rates, index, band and reasons.

One shaped entry per depot from its attributed counts, hire durations
and backlog, against the fleet figures the report passes in. The
totals entry reuses the same builder on attributed sums, so depot
rows and totals can never drift apart in shape.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.depot_throughput_counts import MOVEMENT_KEYS as _MOVEMENT_KEYS
from kitward.depot_throughput_counts import SECONDS_PER_DAY
from kitward.depot_throughput_counts import percent as _percent
from kitward.trend_support import rounded as _two_decimals


def duration_figures(seconds: list[int]) -> dict[str, Any]:
    if not seconds:
        keys = ("average_hire_days", "median_hire_days", "shortest_hire_days")
        return {
            "returned_rentals_measured": 0,
            **dict.fromkeys(keys, None),
            "longest_hire_days": None,
        }
    ordered = sorted(seconds)
    middle = len(ordered) // 2
    median = (
        Fraction(ordered[middle])
        if len(ordered) % 2
        else Fraction(ordered[middle - 1] + ordered[middle], 2)
    )
    return {
        "returned_rentals_measured": len(seconds),
        "average_hire_days": _two_decimals(Fraction(sum(seconds), len(seconds) * SECONDS_PER_DAY)),
        "median_hire_days": _two_decimals(median / SECONDS_PER_DAY),
        "shortest_hire_days": _two_decimals(Fraction(ordered[0], SECONDS_PER_DAY)),
        "longest_hire_days": _two_decimals(Fraction(ordered[-1], SECONDS_PER_DAY)),
    }


def row(
    depot: dict[str, Any],
    *,
    counts: dict[str, int],
    durations: list[int],
    backlog: dict[str, int],
    window_seconds: int,
    fleet_movements: int,
    fleet_assets: int,
    fleet_late_rate: Fraction | None,
) -> dict[str, Any]:
    def per_day(count: int) -> float:
        return _two_decimals(Fraction(count * SECONDS_PER_DAY, window_seconds))

    assets, rentable = int(depot["asset_count"]), int(depot["rentable_asset_count"])
    movements = sum(counts[key] for key in _MOVEMENT_KEYS)
    index = (
        Fraction(movements, assets) / Fraction(fleet_movements, fleet_assets) * 100
        if assets > 0 and fleet_movements > 0 and fleet_assets > 0
        else None
    )
    late_rate = (
        Fraction(counts["late_returns"] * 100, counts["returns"]) if counts["returns"] > 0 else None
    )
    backlog_items = backlog["overdue_out_at_end"] + backlog["maintenance_open_at_end"]
    net_flow = (
        counts["return_lines"]
        + counts["transfers_in"]
        - counts["checkout_lines"]
        - counts["transfers_out"]
    )
    flags = (
        (not depot["active"], "inactive"),
        (assets == 0, "no_assets"),
        (movements == 0, "no_movements"),
        (counts["checkouts"] > 0 and counts["returns"] == 0, "no_returns"),
        (net_flow > 0, "net_inflow"),
        (net_flow < 0, "net_outflow"),
        (index is not None and index >= 110, "throughput_above_fleet"),
        (index is not None and index < 90, "throughput_below_fleet"),
        (
            late_rate is not None and fleet_late_rate is not None and late_rate > fleet_late_rate,
            "late_returns_above_fleet",
        ),
        (backlog_items > 0, "backlog_present"),
        (int(depot["unrentable_asset_count"]) > 0, "unrentable_assets"),
    )
    band = (
        "unrated"
        if index is None
        else "busy"
        if index >= 110
        else "steady"
        if index >= 90
        else "quiet"
        if index >= 70
        else "idle"
    )
    shaped: dict[str, Any] = {
        "depot_code": depot["depot_code"],
        "name": depot["name"],
        "active": bool(depot["active"]),
        "rank": None,
        "band": band,
        "throughput_index": _two_decimals(index) if index is not None else None,
        "asset_count": assets,
        "rentable_asset_count": rentable,
        "unrentable_asset_count": int(depot["unrentable_asset_count"]),
    }
    shaped.update(counts)
    shaped.update(
        {
            "counter_movements": movements,
            "movement_share_percent": _percent(movements, fleet_movements),
            "movements_per_day": per_day(movements),
            "checkouts_per_day": per_day(counts["checkouts"]),
            "returns_per_day": per_day(counts["returns"]),
            "movements_per_asset": (
                _two_decimals(Fraction(movements, assets)) if assets > 0 else None
            ),
            "movements_per_rentable_asset": (
                _two_decimals(Fraction(movements, rentable)) if rentable > 0 else None
            ),
            "returns_per_checkout_percent": _percent(counts["returns"], counts["checkouts"]),
            "late_return_rate_percent": _percent(counts["late_returns"], counts["returns"]),
            "inspection_pass_rate_percent": _percent(
                counts["inspections_pass"], counts["inspections"]
            ),
            "net_asset_flow": net_flow,
        }
    )
    shaped.update(duration_figures(durations))
    shaped.update(backlog)
    shaped["backlog_items"] = backlog_items
    shaped["reasons"] = [name for flagged, name in flags if flagged]
    return shaped
