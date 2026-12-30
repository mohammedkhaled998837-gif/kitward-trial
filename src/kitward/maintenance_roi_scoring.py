"""Scoring layer for the maintenance ROI report.

Boundary checks, exact-rational presentation, the raw per-asset
bucket shape, and the derived ratios/flags/bands each bucket is
finished with. Loading and report assembly live in
``maintenance_roi``.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.timeparse import parse_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import merged_seconds as merged_seconds
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded
from kitward.trend_support import rounded_cents as rounded_cents

UTC = timezone.utc
Instant = datetime | str

SECONDS_PER_DAY = 86_400
MAX_WINDOW_DAYS = 3_660
BANDS = ("strong", "healthy", "marginal", "loss_making", "no_spend", "idle")
FRACTIONAL = re.compile(r"\.\d")


def instant(value: Instant, *, field: str) -> datetime:
    """An aware whole-second instant; fractions refused, not truncated."""
    if isinstance(value, str):
        if FRACTIONAL.search(value):
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        return parse_instant(value, field=field)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError(f"{field} must be a timezone-aware datetime", code="bad_time")
    if value.microsecond:
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    return value.astimezone(UTC)


two_decimals = rounded


def band(revenue_cents: int, roi: Fraction | None) -> str:
    if roi is None:
        return "no_spend" if revenue_cents > 0 else "idle"
    return (
        "strong"
        if roi >= 300
        else "healthy"
        if roi >= 100
        else ("marginal" if roi >= 0 else "loss_making")
    )


SUM_FIELDS = (
    "orders", "cost_cents", "preventive_orders", "preventive_cost_cents",
    "corrective_orders", "corrective_cost_cents", "open_orders", "committed_cents",
    "downtime_seconds", "rented_seconds", "exposure_seconds",
    "lost_revenue_estimate_cents",
)  # fmt: skip


def blank() -> dict[str, Any]:
    return {**dict.fromkeys(SUM_FIELDS, 0), "downtime_intervals": [],
            "rented_intervals": [], "rental_ids": set(),
            "revenue_by_kind": {"rental": 0, "late": 0, "damage": 0}}  # fmt: skip


def finish(figures: dict[str, Any]) -> dict[str, Any]:
    """Derived exact ratios for one asset, group or total bucket."""
    cost = int(figures["cost_cents"])
    revenue = sum(figures["revenue_by_kind"].values())
    net = revenue - cost
    roi = Fraction(net * 100, cost) if cost > 0 else None
    downtime = int(figures["downtime_seconds"])
    rented = int(figures["rented_seconds"])
    exposure = int(figures["exposure_seconds"])
    operating = max(exposure - downtime, 0)
    corrective = int(figures["corrective_orders"])
    flags = [
        name
        for name, hit in (
            ("cost_exceeds_revenue", cost > 0 and revenue < cost),
            ("corrective_dominant", cost > 0 and figures["corrective_cost_cents"] * 2 > cost),
            ("no_preventive", corrective > 0 and figures["preventive_orders"] == 0),
            ("high_downtime", exposure > 0 and downtime * 10 > exposure),
        )
        if hit
    ]
    kinds = figures["revenue_by_kind"]
    return {
        "maintenance_orders": figures["orders"], "maintenance_cost_cents": cost,
        "preventive_orders": figures["preventive_orders"],
        "preventive_cost_cents": figures["preventive_cost_cents"],
        "corrective_orders": corrective, "corrective_cost_cents": figures["corrective_cost_cents"],
        "preventive_share_percent": percent(int(figures["preventive_cost_cents"]), cost),
        "open_orders": figures["open_orders"], "committed_cents": figures["committed_cents"],
        "rental_revenue_cents": kinds["rental"], "late_revenue_cents": kinds["late"],
        "damage_revenue_cents": kinds["damage"], "revenue_cents": revenue, "net_cents": net,
        "maintenance_roi_percent": two_decimals(roi) if roi is not None else None,
        "revenue_per_maintenance_cent": two_decimals(Fraction(revenue, cost)) if cost else None,
        "cost_to_revenue_percent": percent(cost, revenue), "band": band(revenue, roi),
        "flags": flags, "exposure_seconds": exposure, "downtime_seconds": downtime,
        "downtime_days": two_decimals(Fraction(downtime, SECONDS_PER_DAY)),
        "availability_percent": percent(exposure - downtime, exposure),
        "rented_seconds": rented, "utilization_percent": percent(rented, exposure),
        "rental_count": len(figures["rental_ids"]),
        "cost_per_rented_day_cents": (
            two_decimals(Fraction(cost * SECONDS_PER_DAY, rented)) if rented else None),
        "mean_repair_hours": (
            two_decimals(Fraction(downtime, figures["orders"] * 3600))
            if figures["orders"] else None),
        "mean_days_between_corrective": (
            two_decimals(Fraction(operating, corrective * SECONDS_PER_DAY))
            if corrective else None),
        "lost_revenue_estimate_cents": figures["lost_revenue_estimate_cents"], "_roi": roi,
    }  # fmt: skip


def absorb(target: dict[str, Any], source: dict[str, Any]) -> None:
    """Add one asset's raw figures into a group or total bucket.

    Intervals stay per asset: merging across assets would erase
    simultaneous downtime, so buckets absorb precomputed seconds.
    """
    for field in SUM_FIELDS:
        target[field] += source[field]
    for kind in target["revenue_by_kind"]:
        target["revenue_by_kind"][kind] += source["revenue_by_kind"][kind]
    target["rental_ids"] |= source["rental_ids"]
