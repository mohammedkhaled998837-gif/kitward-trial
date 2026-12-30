"""Scoring layer for the asset ROI ranking report.

Boundary checks, exact-rational presentation, payback banding, the
first paid-back crossing, and the per-asset entry each ranked row is
shaped with. Cohort loading and report assembly live in
``asset_roi_ranking``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import score_band, two_decimals
from kitward.markers import stored_moment
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import rounded_cents as rounded_cents

Instant = datetime | str

SECONDS_PER_DAY = 86_400
SECONDS_PER_YEAR = 365 * SECONDS_PER_DAY
MAX_LIMIT = 1000
BANDS = (
    "paid_back",
    "near_payback",
    "halfway",
    "building",
    "no_return",
    "under_water",
    "no_cost_basis",
)


def checked_instant(value: Instant | None, *, field: str) -> datetime:
    # Shared helper: offset-less/broken/wide tzinfo and overlong text
    # refuse typed bad_time instead of reading local time, crashing
    # raw, or rendering the refused value whole.
    return stored_moment(value, field=field)


def band(net_cents: int, replacement_cents: int, payback: Fraction | None) -> str:
    if payback is None:
        return "no_cost_basis"
    if payback >= 50:
        return score_band(payback, BANDS[:3], (100, 75, 50))
    if net_cents > 0:
        return "building"
    if net_cents == 0:
        return "no_return"
    return "under_water"


def first_paid_back_at(events: list[tuple[datetime, int]], replacement_cents: int) -> str | None:
    """First instant the grouped running net reached replacement cost."""
    if replacement_cents <= 0:
        return None
    running = 0
    index = 0
    ordered = sorted(events)
    while index < len(ordered):
        instant = ordered[index][0]
        while index < len(ordered) and ordered[index][0] == instant:
            running += ordered[index][1]
            index += 1
        if running >= replacement_cents:
            return format_instant(instant)
    return None


def entry(
    row: dict[str, Any],
    charge_events: list[tuple[datetime, int, str]],
    maintenance_events: list[tuple[datetime, int]],
    rental_count: int,
    rented_seconds: int,
    moment: datetime,
) -> tuple[dict[str, Any], Fraction | None]:
    in_service = parse_instant(str(row["created_at"]), field="created_at")
    age_seconds = int((moment - in_service).total_seconds())
    replacement_cents = int(row["replacement_cents"])

    by_kind = {"rental": 0, "late": 0, "damage": 0}
    for _instant, share, kind in charge_events:
        by_kind[kind] += share
    revenue_cents = sum(by_kind.values())
    maintenance_cents = sum(cost for _instant, cost in maintenance_events)
    net_cents = revenue_cents - maintenance_cents

    payback = Fraction(net_cents * 100, replacement_cents) if replacement_cents > 0 else None
    paid_back = payback is not None and payback >= 100
    remaining_cents = max(replacement_cents - net_cents, 0) if replacement_cents > 0 else 0
    timeline = [(instant, share) for instant, share, _kind in charge_events] + [
        (instant, -cost) for instant, cost in maintenance_events
    ]

    annualised_net: int | None = None
    annualised_roi: Fraction | None = None
    if age_seconds > 0:
        annualised_net = rounded_cents(Fraction(net_cents * SECONDS_PER_YEAR, age_seconds))
        if replacement_cents > 0:
            annualised_roi = Fraction(
                net_cents * 100 * SECONDS_PER_YEAR, replacement_cents * age_seconds
            )

    projected_days: Fraction | None = None
    projected_at: str | None = None
    if paid_back:
        projected_days = Fraction(0)
    elif replacement_cents > 0 and net_cents > 0 and age_seconds > 0:
        projected_days = Fraction(remaining_cents * age_seconds, net_cents * SECONDS_PER_DAY)
        seconds = Fraction(remaining_cents * age_seconds, net_cents)
        whole_seconds = -(-seconds.numerator // seconds.denominator)
        projected_at = format_instant(moment + timedelta(seconds=whole_seconds))

    return {
        "asset_code": row["code"],
        "name": row["name"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "in_service_at": format_instant(in_service),
        "age_days": age_seconds // SECONDS_PER_DAY,
        "age_seconds": age_seconds,
        "replacement_cents": replacement_cents,
        "rental_revenue_cents": by_kind["rental"],
        "late_revenue_cents": by_kind["late"],
        "damage_revenue_cents": by_kind["damage"],
        "revenue_cents": revenue_cents,
        "maintenance_orders": len(maintenance_events),
        "maintenance_cost_cents": maintenance_cents,
        "net_cents": net_cents,
        "payback_percent": two_decimals(payback) if payback is not None else None,
        "band": band(net_cents, replacement_cents, payback),
        "paid_back": paid_back,
        "remaining_to_payback_cents": remaining_cents,
        "first_paid_back_at": first_paid_back_at(timeline, replacement_cents),
        "annualised_net_cents": annualised_net,
        "annualised_roi_percent": (
            two_decimals(annualised_roi) if annualised_roi is not None else None
        ),
        "projected_payback_days": (
            two_decimals(projected_days) if projected_days is not None else None
        ),
        "projected_payback_at": projected_at,
        "rental_count": rental_count,
        "rented_seconds": rented_seconds,
        "net_per_rented_day_cents": (
            two_decimals(Fraction(net_cents * SECONDS_PER_DAY, rented_seconds))
            if rented_seconds > 0
            else None
        ),
    }, payback
