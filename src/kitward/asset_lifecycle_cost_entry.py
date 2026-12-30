"""Per-asset lifecycle entry shaping and exact arithmetic.

The capital/maintenance/revenue account for one asset, built from
figures the report module has already loaded and attributed.
Percentages are exact rationals rounded half-up at presentation;
projections are labelled run-rate models, never promises.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import score_band
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

SECONDS_PER_DAY = 86_400
DAYS_PER_YEAR = 365


def round_cents(value: Fraction) -> int:
    """An exact fraction of cents rounded half away from zero."""
    sign = -1 if value < 0 else 1
    magnitude = abs(value)
    return sign * ((2 * magnitude.numerator + magnitude.denominator) // (2 * magnitude.denominator))


def band(revenue: int, lifecycle_cost: int) -> tuple[str, Fraction | None]:
    if lifecycle_cost <= 0:
        return "no_cost", None
    recovery = Fraction(revenue * 100, lifecycle_cost)
    if revenue <= 0:
        return "no_revenue", recovery
    labels = ("recovered", "near", "behind", "deep")
    return score_band(recovery, labels, (100, 75, 40)), recovery


def asset_entry(
    row: dict[str, Any],
    *,
    as_of: datetime,
    life_years: int,
    salvage_percent: int,
    maintenance: dict[str, int],
    booked_seconds: int,
    hires: int,
    revenue_cents: int,
) -> dict[str, Any]:
    in_service = parse_instant(str(row["created_at"]), field="created_at")
    age_seconds = int((as_of - in_service).total_seconds())
    life_seconds = life_years * DAYS_PER_YEAR * SECONDS_PER_DAY
    replacement = int(row["replacement_cents"])
    salvage = round_cents(Fraction(replacement * salvage_percent, 100))
    base = replacement - salvage
    consumed_seconds = min(age_seconds, life_seconds)
    accumulated = round_cents(Fraction(base * consumed_seconds, life_seconds))
    book_value = replacement - accumulated
    maintenance_cents = maintenance["done_cents"]
    lifecycle_cost = accumulated + maintenance_cents
    net_position = revenue_cents - lifecycle_cost
    band_name, recovery = band(revenue_cents, lifecycle_cost)
    downtime_seconds = maintenance["downtime_seconds"]
    remaining_seconds = max(0, life_seconds - age_seconds)

    projected_maintenance: int | None = None
    projected_total: int | None = None
    projected_net: int | None = None
    if age_seconds > 0:
        projected_maintenance = round_cents(
            Fraction(maintenance_cents * remaining_seconds, age_seconds)
        )
        projected_total = base + maintenance_cents + projected_maintenance
        projected_revenue = revenue_cents + round_cents(
            Fraction(revenue_cents * remaining_seconds, age_seconds)
        )
        projected_net = projected_revenue - projected_total

    reasons = []
    if age_seconds >= life_seconds:
        reasons.append("past_planning_life")
    if accumulated >= base and base > 0:
        reasons.append("fully_depreciated")
    if maintenance_cents > accumulated and maintenance_cents > 0:
        reasons.append("maintenance_exceeds_depreciation")
    if hires == 0:
        reasons.append("never_hired")
    if age_seconds > 0 and downtime_seconds * 10 >= age_seconds:
        reasons.append("downtime_high")
    if band_name in ("deep", "no_revenue"):
        reasons.append("cost_not_recovered")

    booked_days = Fraction(booked_seconds, SECONDS_PER_DAY)
    return {
        "asset_code": row["code"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "in_service_at": format_instant(in_service),
        "age_days": rounded(Fraction(age_seconds, SECONDS_PER_DAY)),
        "life_years": life_years,
        "life_consumed_percent": rounded(Fraction(consumed_seconds * 100, life_seconds)),
        "replacement_cents": replacement,
        "salvage_cents": salvage,
        "depreciable_base_cents": base,
        "accumulated_depreciation_cents": accumulated,
        "book_value_cents": book_value,
        "maintenance_orders": maintenance["done_orders"],
        "maintenance_cents": maintenance_cents,
        "committed_maintenance_orders": maintenance["open_orders"],
        "committed_maintenance_cents": maintenance["open_cents"],
        "downtime_days": rounded(Fraction(downtime_seconds, SECONDS_PER_DAY)),
        "lifecycle_cost_cents": lifecycle_cost,
        "hires": hires,
        "booked_days": rounded(booked_days),
        "revenue_cents": revenue_cents,
        "net_position_cents": net_position,
        "cost_recovery_percent": rounded(recovery) if recovery is not None else None,
        "band": band_name,
        "cost_per_booked_day_cents": (
            rounded(Fraction(lifecycle_cost) / booked_days) if booked_seconds > 0 else None
        ),
        "revenue_per_booked_day_cents": (
            rounded(Fraction(revenue_cents) / booked_days) if booked_seconds > 0 else None
        ),
        "annualised_cost_cents": (
            round_cents(Fraction(lifecycle_cost * DAYS_PER_YEAR * SECONDS_PER_DAY, age_seconds))
            if age_seconds > 0
            else None
        ),
        "remaining_life_days": rounded(Fraction(remaining_seconds, SECONDS_PER_DAY)),
        "projected_maintenance_cents": projected_maintenance,
        "projected_total_lifecycle_cents": projected_total,
        "projected_net_position_cents": projected_net,
        "reasons": reasons,
    }
