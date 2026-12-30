"""Support for the fleet age profile: bounds, bands and summaries.

Age is exact seconds from each asset's ``created_at``; presentation
in days and 365-day years is two decimals, half away from zero, and
never feeds a decision. Bands split on exact age in 365-day years,
lower bound inclusive, so an asset exactly 365 days old is in
``1_to_3y``, not ``under_1y``. The value-weighted mean age weights
each asset by replacement cost and is ``None`` when a group carries
no replacement value to weight by.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import evaluation_instant as evaluation_instant
from kitward.asset_report_support import score_band
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str

DAY_SECONDS = 86_400
YEAR_SECONDS = 365 * DAY_SECONDS
MAX_LIMIT = 1000
MAX_LIFE_YEARS = 50
STATUSES = ("available", "maintenance", "retired", "lost")
WORKING = ("available", "maintenance")
# (band, lower bound in exact age seconds); the last band is open-ended.
BANDS = (
    ("under_1y", 0),
    ("1_to_3y", YEAR_SECONDS),
    ("3_to_5y", 3 * YEAR_SECONDS),
    ("5_to_10y", 5 * YEAR_SECONDS),
    ("over_10y", 10 * YEAR_SECONDS),
)


def band(age_seconds: int) -> str:
    labels = tuple(name for name, _ in reversed(BANDS))
    bounds = tuple(lower for _, lower in reversed(BANDS[1:]))
    return score_band(age_seconds, labels, bounds)


def entry(row: dict[str, Any], as_of: datetime, life_seconds: int) -> dict[str, Any]:
    in_service = parse_instant(str(row["created_at"]), field="created_at")
    age_seconds = int((as_of - in_service).total_seconds())
    return {
        "asset_code": row["code"],
        "name": row["name"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "in_service_at": format_instant(in_service),
        "in_service_year": in_service.year,
        "age_seconds": age_seconds,
        "age_days": rounded(Fraction(age_seconds, DAY_SECONDS)),
        "age_years": rounded(Fraction(age_seconds, YEAR_SECONDS)),
        "band": band(age_seconds),
        "replacement_cents": int(row["replacement_cents"]),
        "meter_hours": int(row["meter_hours"]),
        "past_life": age_seconds > life_seconds,
        "remaining_life_percent": rounded(
            Fraction((life_seconds - age_seconds) * 100, life_seconds)
        ),
    }


def summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Count, age and value figures for one group of assets."""
    count = len(entries)
    ages = sorted(int(item["age_seconds"]) for item in entries)
    replacement = sum(int(item["replacement_cents"]) for item in entries)
    past_life = [item for item in entries if item["past_life"]]
    if count:
        middle = count // 2
        median = (
            Fraction(ages[middle]) if count % 2 else Fraction(ages[middle - 1] + ages[middle], 2)
        )
        mean: Fraction | None = Fraction(sum(ages), count)
    else:
        median = None
        mean = None
    weighted = (
        Fraction(
            sum(int(item["age_seconds"]) * int(item["replacement_cents"]) for item in entries),
            replacement,
        )
        if replacement > 0
        else None
    )
    return {
        "asset_count": count,
        "replacement_cents": replacement,
        "mean_age_seconds": None if mean is None else rounded(mean),
        "mean_age_days": None if mean is None else rounded(mean / DAY_SECONDS),
        "mean_age_years": None if mean is None else rounded(mean / YEAR_SECONDS),
        "median_age_days": None if median is None else rounded(median / DAY_SECONDS),
        "min_age_days": None if not ages else rounded(Fraction(ages[0], DAY_SECONDS)),
        "max_age_days": None if not ages else rounded(Fraction(ages[-1], DAY_SECONDS)),
        "value_weighted_mean_age_days": (
            None if weighted is None else rounded(weighted / DAY_SECONDS)
        ),
        "past_life_count": len(past_life),
        "past_life_replacement_cents": sum(int(item["replacement_cents"]) for item in past_life),
    }
