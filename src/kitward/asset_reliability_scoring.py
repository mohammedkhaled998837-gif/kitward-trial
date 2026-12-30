"""Per-asset reliability scoring: exact arithmetic, bands and entries.

The scoring layer behind ``asset_reliability``: exact-rational
presentation, merged-interval seconds, availability bands, the
per-asset entry figures, and pooled/rollup aggregation. Loading and
report assembly live in ``asset_reliability``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from itertools import pairwise
from typing import Any

from kitward.asset_report_support import merged_seconds, score_band
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as percent

BANDS = ("excellent", "good", "watch", "poor", "critical", "insufficient_data")
MIN_EXPOSURE_DAYS = 7
REPEAT_GAP = timedelta(days=30)
DAY_SECONDS = 86_400


def round2(value: Fraction) -> float:
    return float(
        (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
            Decimal("0.01"), ROUND_HALF_UP
        )
    )


def days(seconds: int) -> float:
    return round2(Fraction(seconds, DAY_SECONDS))


def band(exposure_seconds: int, uptime_seconds: int) -> str:
    if exposure_seconds < MIN_EXPOSURE_DAYS * DAY_SECONDS:
        return "insufficient_data"
    availability = Fraction(uptime_seconds * 100, exposure_seconds)
    return score_band(availability, BANDS[:5], (99, 97, 90, 75))


def entry(
    row: dict[str, Any],
    orders: list[dict[str, Any]],
    inspections: dict[str, int],
    hire: dict[str, Any],
    window_start: datetime,
    window_end: datetime,
) -> dict[str, Any]:
    registered = parse_instant(str(row["created_at"]), field="created_at")
    effective_start = max(window_start, registered)
    exposure = int((window_end - effective_start).total_seconds())
    failures: list[dict[str, Any]] = []
    scheduled = 0
    cancelled = 0
    for order in orders:
        if order["ends_at"] <= effective_start or order["starts_at"] >= window_end:
            continue
        if order["status"] == "scheduled":
            scheduled += 1
        elif order["status"] == "cancelled":
            cancelled += 1
        else:
            failures.append(order)
    repair_intervals = [
        (max(order["starts_at"], effective_start), min(order["ends_at"], window_end))
        for order in failures
    ]
    repair = merged_seconds(repair_intervals)
    uptime = exposure - repair
    failure_count = len(failures)
    hire_intervals = [
        (max(starts, effective_start), min(ends, window_end))
        for starts, ends in hire["intervals"]
        if min(ends, window_end) > max(starts, effective_start)
    ]
    hire_seconds = merged_seconds(hire_intervals)
    starts = sorted(order["starts_at"] for order in failures)
    gaps = [int((later - earlier).total_seconds()) for earlier, later in pairwise(starts)]
    midpoint = effective_start + (window_end - effective_start) / 2
    first_half = sum(1 for moment in starts if moment < midpoint)
    second_half = failure_count - first_half
    trend = (
        "no_failures"
        if failure_count == 0
        else "improving"
        if second_half < first_half
        else "worsening"
        if second_half > first_half
        else "stable"
    )
    band_name = band(exposure, uptime)
    repeats = sum(1 for gap in gaps if gap <= int(REPEAT_GAP.total_seconds()))
    reason_flags = (
        (band_name == "insufficient_data", "short_exposure"),
        (failure_count == 0, "no_failures"),
        (repeats > 0, "repeat_failures"),
        (trend == "worsening", "worsening_trend"),
        (inspections["fail"] > inspections["pass"], "inspection_failures"),
    )
    reasons = [name for flag, name in reason_flags if flag]
    cost = sum(int(order["cost_cents"]) for order in failures)
    return {
        "asset_code": row["code"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "registered_at": format_instant(registered),
        "partial_window": effective_start > window_start,
        "exposure_seconds": exposure,
        "exposure_days": days(exposure),
        "repair_seconds": repair,
        "uptime_seconds": uptime,
        "availability_percent": percent(uptime, exposure),
        "failure_count": failure_count,
        "scheduled_orders": scheduled,
        "cancelled_orders": cancelled,
        "mtbf_days": round2(Fraction(uptime, failure_count * DAY_SECONDS))
        if failure_count
        else None,
        "mttr_days": round2(Fraction(repair, failure_count * DAY_SECONDS))
        if failure_count
        else None,
        "failure_rate_per_1000_days": round2(
            Fraction(failure_count * 1000 * DAY_SECONDS, exposure)
        ),
        "longest_repair_seconds": max(
            (int((ends - begins).total_seconds()) for begins, ends in repair_intervals),
            default=0,
        ),
        "maintenance_cost_cents": cost,
        "cost_per_failure_cents": (
            round2(Fraction(cost, failure_count)) if failure_count else None
        ),
        "hire_seconds": hire_seconds,
        "hire_days": days(hire_seconds),
        "hires_started": int(hire["started"]),
        "hires_completed": int(hire["completed"]),
        "failures_per_100_hire_days": (
            round2(Fraction(failure_count * 100 * DAY_SECONDS, hire_seconds))
            if hire_seconds
            else None
        ),
        "inspections_pass": inspections["pass"],
        "inspections_fail": inspections["fail"],
        "inspection_pass_rate_percent": percent(
            inspections["pass"], inspections["pass"] + inspections["fail"]
        ),
        "inspection_damage_cents": inspections["damage_cents"],
        "mean_gap_days": round2(Fraction(sum(gaps), len(gaps) * DAY_SECONDS)) if gaps else None,
        "min_gap_days": days(min(gaps)) if gaps else None,
        "max_gap_days": days(max(gaps)) if gaps else None,
        "repeat_failures_within_30_days": repeats,
        "failures_first_half": first_half,
        "failures_second_half": second_half,
        "trend": trend,
        "last_failure_at": format_instant(starts[-1]) if starts else None,
        "days_since_last_failure": (
            days(int((window_end - starts[-1]).total_seconds())) if starts else None
        ),
        "band": band_name,
        "reasons": reasons,
    }


def pooled(entries: list[dict[str, Any]]) -> dict[str, Any]:
    exposure = sum(int(entry["exposure_seconds"]) for entry in entries)
    repair = sum(int(entry["repair_seconds"]) for entry in entries)
    failures = sum(int(entry["failure_count"]) for entry in entries)
    uptime = exposure - repair
    return {
        "asset_count": len(entries),
        "exposure_seconds": exposure,
        "repair_seconds": repair,
        "uptime_seconds": uptime,
        "availability_percent": percent(uptime, exposure),
        "failure_count": failures,
        "mtbf_days": round2(Fraction(uptime, failures * DAY_SECONDS)) if failures else None,
        "mttr_days": round2(Fraction(repair, failures * DAY_SECONDS)) if failures else None,
        "maintenance_cost_cents": sum(int(entry["maintenance_cost_cents"]) for entry in entries),
    }


def rollups(entries: list[dict[str, Any]], field: str, label: str) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in entries:
        groups.setdefault(str(item[field]), []).append(item)
    return [{label: code, **pooled(groups[code])} for code in sorted(groups)]
