"""Scoring layer for the maintenance effectiveness report.

Boundary checks, exact presentation arithmetic, the raw-figure bucket
shape, and the derived rates and 0-100 score shared by per-asset
entries, depot/category rollups, kind and month buckets, and totals.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.asset_report_support import DAY_SECONDS as SECONDS_PER_DAY
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import _FRACTIONAL as _FRACTIONAL
from kitward.timeparse import UTC as UTC
from kitward.timeparse import Instant as Instant
from kitward.timeparse import require_window
from kitward.trend_support import MAX_LIMIT as MAX_LIMIT
from kitward.trend_support import MAX_WINDOW_DAYS as MAX_WINDOW_DAYS
from kitward.trend_support import merged_seconds as merged_seconds
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as two_decimals
from kitward.validation import bounded_check, require_code

MAX_REPEAT_DAYS = 365
BANDS = ("excellent", "effective", "mixed", "ineffective", "unrated")


def instant(value: Instant, *, field: str) -> datetime:
    """An aware whole-second instant; fractions refused, not truncated."""
    result = markers.checked_moment(
        value,
        field=field,
        fractional_regex=True,
        naive_message=f"{field} must be a timezone-aware datetime",
        type_message=f"{field} must be a timezone-aware datetime",
        micro_message=f"{field} must not carry fractional seconds",
    )
    assert result is not None  # a required instant never defaults
    return result


_bounded = bounded_check("{field} must be a whole number from {low} to {high}")


def checked(value: int | None, *, field: str, low: int, high: int) -> int | None:
    """Hand-checked so an absurd digit count is never rendered."""
    if value is None:
        return None
    return _bounded(value, field=field, low=low, high=high)


def checked_window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime]:
    """The report window: aware instants, ordered, within the cap."""
    start = instant(starts_at, field="starts_at")
    end = instant(ends_at, field="ends_at")
    require_window(start, end)
    if end - start > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError(f"window must span at most {MAX_WINDOW_DAYS} days", code="bad_window")
    return start, end


def checked_filters(
    store: Store, depot_code: str | None, category_code: str | None
) -> tuple[str | None, str | None]:
    """Optional depot/category filters, refused by name when unknown."""
    depot_filter = category_filter = None
    if depot_code is not None:
        depot_filter = require_code(depot_code, field="depot_code")
        if store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_filter,)) is None:
            raise NotFoundError(f"no depot with code {depot_filter!r}", code="depot_not_found")
    if category_code is not None:
        category_filter = require_code(category_code, field="category_code")
        if store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_filter,)) is None:
            raise NotFoundError(f"no category {category_filter!r}", code="category_not_found")
    return depot_filter, category_filter


SUM_FIELDS = (
    "orders",
    "preventive_orders",
    "corrective_orders",
    "cost_cents",
    "preventive_cost_cents",
    "corrective_cost_cents",
    "downtime_seconds",
    "preventive_downtime_seconds",
    "corrective_downtime_seconds",
    "judged_orders",
    "first_time_fix_orders",
    "unjudged_orders",
    "repeat_orders",
    "repeat_gap_seconds",
    "open_orders",
    "cancelled_orders",
    "exposure_seconds",
    "clipped_downtime_seconds",
)


def blank() -> dict[str, Any]:
    return {**dict.fromkeys(SUM_FIELDS, 0), "clipped_intervals": []}


def band(score: Fraction | None) -> str:
    if score is None:
        return "unrated"
    return (
        "excellent"
        if score >= 85
        else "effective"
        if score >= 70
        else "mixed"
        if score >= 50
        else "ineffective"
    )


def finish(figures: dict[str, Any]) -> dict[str, Any]:
    """Derived exact rates and score for one asset, group or total."""
    orders = int(figures["orders"])
    corrective = int(figures["corrective_orders"])
    judged = int(figures["judged_orders"])
    exposure = int(figures["exposure_seconds"])
    clipped = int(figures["clipped_downtime_seconds"])
    components: list[dict[str, Any]] = []

    def component(name: str, maximum: int, earned: Fraction | None) -> None:
        components.append({"name": name, "max_points": maximum,
            "points": two_decimals(earned) if earned is not None else None, "_earned": earned,
        })  # fmt: skip

    component(
        "planned_share",
        30,
        Fraction(30 * figures["preventive_orders"], orders) if orders else None,
    )
    component(
        "first_time_fix",
        30,
        Fraction(30 * figures["first_time_fix_orders"], judged) if judged else None,
    )
    component(
        "no_repeat_failures",
        20,
        Fraction(20 * (corrective - figures["repeat_orders"]), corrective)
        if corrective
        else (Fraction(20) if orders else None),
    )
    component(
        "availability",
        20,
        Fraction(20 * max(exposure - clipped, 0), exposure) if orders and exposure else None,
    )
    available = [c for c in components if c["_earned"] is not None]
    score: Fraction | None = None
    if orders and available:
        earned = sum((c["_earned"] for c in available), Fraction(0))
        maximum = sum(c["max_points"] for c in available)
        score = earned * 100 / maximum
    for entry in components:
        del entry["_earned"]
    flags = [
        name
        for name, hit in (
            ("corrective_dominant", orders > 0 and corrective * 2 > orders),
            ("no_preventive", corrective > 0 and figures["preventive_orders"] == 0),
            ("repeat_failures", figures["repeat_orders"] > 0),
            (
                "low_first_time_fix",
                judged > 0 and figures["first_time_fix_orders"] * 5 < judged * 4,
            ),
            ("high_downtime", exposure > 0 and clipped * 10 > exposure),
            ("mostly_unjudged", orders > 0 and figures["unjudged_orders"] * 2 > orders),
        )
        if hit
    ]
    return {
        "orders": orders,
        "preventive_orders": figures["preventive_orders"],
        "corrective_orders": corrective,
        "planned_share_percent": percent(int(figures["preventive_orders"]), orders),
        "cost_cents": figures["cost_cents"],
        "preventive_cost_cents": figures["preventive_cost_cents"],
        "corrective_cost_cents": figures["corrective_cost_cents"],
        "planned_cost_share_percent": percent(
            int(figures["preventive_cost_cents"]), int(figures["cost_cents"])
        ),
        "downtime_seconds": figures["downtime_seconds"],
        "downtime_days": two_decimals(Fraction(figures["downtime_seconds"], SECONDS_PER_DAY)),
        "preventive_downtime_seconds": figures["preventive_downtime_seconds"],
        "corrective_downtime_seconds": figures["corrective_downtime_seconds"],
        "planned_downtime_share_percent": percent(
            int(figures["preventive_downtime_seconds"]), int(figures["downtime_seconds"])
        ),
        "mean_downtime_hours_per_order": (
            two_decimals(Fraction(figures["downtime_seconds"], orders * 3600)) if orders else None
        ),
        "cost_per_downtime_hour_cents": (
            two_decimals(Fraction(figures["cost_cents"] * 3600, figures["downtime_seconds"]))
            if figures["downtime_seconds"]
            else None
        ),
        "judged_orders": judged,
        "first_time_fix_orders": figures["first_time_fix_orders"],
        "unjudged_orders": figures["unjudged_orders"],
        "first_time_fix_percent": percent(int(figures["first_time_fix_orders"]), judged),
        "repeat_orders": figures["repeat_orders"],
        "repeat_rate_percent": percent(int(figures["repeat_orders"]), corrective),
        "mean_days_to_repeat": (
            two_decimals(
                Fraction(figures["repeat_gap_seconds"], figures["repeat_orders"] * SECONDS_PER_DAY)
            )
            if figures["repeat_orders"]
            else None
        ),
        "open_orders": figures["open_orders"],
        "cancelled_orders": figures["cancelled_orders"],
        "exposure_seconds": exposure,
        "clipped_downtime_seconds": clipped,
        "availability_percent": percent(max(exposure - clipped, 0), exposure),
        "components": components,
        "effectiveness_score": two_decimals(score) if score is not None else None,
        "band": band(score),
        "flags": flags,
        "_score": score,
    }


def absorb(target: dict[str, Any], source: dict[str, Any]) -> None:
    """Add one asset's raw figures into a group or total bucket."""
    for field in SUM_FIELDS:
        target[field] += source[field]


def rollup_by(
    figures: dict[int, dict[str, Any]],
    asset_rows: dict[int, dict[str, Any]],
    key: str,
    *,
    blank: Any,
    absorb: Any,
    finish: Any,
    drop: str,
) -> list[dict[str, Any]]:
    """Absorb per-asset buckets into depot/category groups, finished."""
    groups: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for asset_id, bucket in figures.items():
        name = str(asset_rows[asset_id][key])
        absorb(groups.setdefault(name, blank()), bucket)
        counts[name] = counts.get(name, 0) + 1
    result = []
    for name in sorted(groups):
        finished = finish(groups[name])
        del finished[drop]
        result.append({key: name, "asset_count": counts[name], **finished})
    return result
