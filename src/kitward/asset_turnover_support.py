"""Support layer for the asset turnover report.

Boundary checks (whole-second instants, bounded limits), exact
arithmetic (half-away-from-zero rounding, percents), banding, and
the group rollup shared by the totals, category, and depot figures.
The report module owns loading and assembly.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as DAY_SECONDS
from kitward.asset_report_support import RENTABLE as RENTABLE
from kitward.errors import ValidationError
from kitward.trend_support import MAX_LIMIT as MAX_LIMIT
from kitward.trend_support import Instant as Instant
from kitward.trend_support import fraction_percent as percent

YEAR_SECONDS = 365 * DAY_SECONDS
BANDS = ("fast", "steady", "slow", "sluggish", "no_revenue", "negative", "unrated")


def checked_limit(value: int) -> int:
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the offending value into the error message.
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LIMIT:
        raise ValidationError(f"limit must be a whole number from 1 to {MAX_LIMIT}", code="bad_int")
    return value


def rounded(value: Fraction, places: int = 2) -> float:
    """An exact fraction at ``places`` decimals, half away from zero."""
    factor = 10**places
    sign = -1 if value < 0 else 1
    magnitude = abs(value) * factor
    scaled = (2 * magnitude.numerator + magnitude.denominator) // (2 * magnitude.denominator)
    return float(sign * scaled / factor)


def band(annualised_percent: Fraction | None, revenue: int) -> str:
    if annualised_percent is None:
        return "unrated"
    if revenue < 0:
        return "negative"
    if revenue == 0:
        return "no_revenue"
    if annualised_percent >= 100:
        return "fast"
    if annualised_percent >= 50:
        return "steady"
    if annualised_percent >= 20:
        return "slow"
    return "sluggish"


def rollup(entries: list[dict[str, Any]], window: int) -> dict[str, Any]:
    replacement = sum(int(e["replacement_cents"]) for e in entries)
    revenue = sum(int(e["revenue_cents"]) for e in entries)
    booked = sum(int(e["booked_seconds"]) for e in entries)
    # Utilisation divides by rentable capacity, so its numerator is
    # rentable booked time only; a retired asset's historical
    # booked days stay in booked_seconds but never inflate it.
    rentable_booked = sum(int(e["booked_seconds"]) for e in entries if e["status"] in RENTABLE)
    capacity = sum(int(e["capacity_seconds"]) for e in entries)
    turnover = None if replacement == 0 else Fraction(revenue * 100, replacement)
    return {
        "asset_count": len(entries),
        "rentable_count": sum(1 for e in entries if e["status"] in RENTABLE),
        "replacement_cents": replacement,
        "revenue_cents": revenue,
        "gross_billed_cents": sum(int(e["gross_billed_cents"]) for e in entries),
        "credits_cents": sum(int(e["credits_cents"]) for e in entries),
        "maintenance_cost_cents": sum(int(e["maintenance_cost_cents"]) for e in entries),
        "net_contribution_cents": sum(int(e["net_contribution_cents"]) for e in entries),
        "hires_started": sum(int(e["hires_started"]) for e in entries),
        "booked_seconds": booked,
        "rentable_booked_seconds": rentable_booked,
        "capacity_seconds": capacity,
        "utilisation_percent": percent(Fraction(rentable_booked), Fraction(capacity)),
        "turnover_percent": None if turnover is None else rounded(turnover),
        "annualised_turnover_percent": (
            None if turnover is None else rounded(turnover * YEAR_SECONDS / window)
        ),
    }
