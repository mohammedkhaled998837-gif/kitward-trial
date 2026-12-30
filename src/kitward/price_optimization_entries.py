"""Per-asset rate-suggestion shaping for price optimization.

Exact arithmetic, the directional hold band, the modelled grid
search over candidate rates, and the entry each asset contributes
to the report. Loading and report assembly stay in
:mod:`kitward.price_optimization`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import checked_int as checked_int
from kitward.price_elasticity import _percent, _rounded

Row = dict[str, Any]


def cents(value: Fraction) -> int:
    quotient = Decimal(value.numerator) / Decimal(value.denominator)
    return int(quotient.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def number(value: Fraction) -> int | float:
    return value.numerator if value.denominator == 1 else _rounded(value)


def median(values: list[Fraction]) -> Fraction:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def suggested_rate(rate: int, percent: int) -> int:
    """The grid rate: exact percent, half-up, at least a cent move."""
    moved = (rate * (100 + percent) + 50) // 100
    if percent > 0:
        return max(moved, rate + 1)
    if percent < 0 and rate > 1:
        return min(moved, rate - 1)
    return max(moved, 1)


def directional(share: Fraction, max_change: int) -> tuple[int, list[str]]:
    if share == 0:
        return -min(20, max_change), ["no_bookings_in_window"]
    bands = (
        (85, 10, "utilization_at_or_above_85_percent"),
        (70, 5, "utilization_at_or_above_70_percent"),
        (40, 0, "utilization_in_hold_band"),
        (25, -5, "utilization_below_40_percent"),
    )
    for floor, move, reason in bands:
        if share * 100 >= floor:
            capped = min(move, max_change) if move > 0 else max(move, -max_change)
            return capped, [reason]
    return -min(15, max_change), ["utilization_below_25_percent"]


def modelled(rate: int, share: Fraction, elasticity: Fraction, sample: int, max_change: int) -> Row:
    """Best grid candidate by projected daily revenue, exact.

    Ties break to the smallest move, then the lower price, so a
    flat model never churns the rate card.
    """
    cap = min(max_change, 10 if sample == 1 else 20 if sample == 2 else max_change)
    scored: list[tuple[Fraction, int, Row]] = []
    for percent in range(-cap, cap + 1, 5):
        suggested = suggested_rate(rate, percent)
        projected = share * (1 + elasticity * Fraction(percent, 100))
        projected = min(max(projected, Fraction(0)), Fraction(1))
        daily = suggested * projected
        row: Row = {
            "change_percent": percent,
            "suggested_daily_rate_cents": suggested,
            "projected_utilization_percent": _rounded(projected * 100),
        }
        scored.append((daily, percent, row))
    best_daily, _best_percent, best = max(scored, key=lambda i: (i[0], -abs(i[1]), -i[1]))
    return {**best, "_daily_exact": best_daily}


def entry(
    asset: Row,
    *,
    measured: tuple[datetime, int, int, Fraction],
    end: datetime,
    starts: list[datetime],
    events: list[tuple[datetime, str, int]],
    median_rate: Fraction,
    elasticity: tuple[Fraction, int, str] | None,
    max_change: int,
) -> Row:
    effective, window_seconds, booked, share = measured
    revenue = sum(
        amount
        for created, kind, amount in events
        if kind == "rental" and effective <= created < end
    )
    rate = int(asset["daily_rate_cents"])
    result: Row = dict(
        asset_code=asset["code"],
        depot_code=asset["depot_code"],
        category_code=asset["category_code"],
        status=asset["status"],
        current_daily_rate_cents=rate,
        category_median_daily_rate_cents=number(median_rate),
        rate_vs_category_median_percent=_percent(Fraction(rate) - median_rate, median_rate),
        effective_window_seconds=window_seconds,
        booked_seconds=booked,
        utilization_percent=_rounded(share * 100) if window_seconds else None,
        bookings_started=sum(1 for moment in starts if effective <= moment < end),
        rental_revenue_cents=revenue,
        revenue_per_window_day_cents=(
            cents(Fraction(revenue * 86400, window_seconds)) if window_seconds else None
        ),
        revenue_per_booked_day_cents=cents(Fraction(revenue * 86400, booked)) if booked else None,
        elasticity=_rounded(elasticity[0]) if elasticity else None,
        elasticity_source=elasticity[2] if elasticity else "none",
        elasticity_sample_count=elasticity[1] if elasticity else 0,
        confidence="none",
        action="insufficient_data",
        suggested_change_percent=0,
        suggested_daily_rate_cents=rate,
        projected_utilization_percent=None,
        baseline_projected_daily_revenue_cents=None,
        projected_daily_revenue_cents=None,
        projected_gain_daily_cents=None,
        projected_gain_percent=None,
        reasons=[],
        _baseline_exact=None,
        _projected_exact=None,
    )
    if window_seconds < 7 * 86400:
        result["reasons"] = ["effective_window_under_7_days"]
        return result
    if rate == 0:
        if median_rate > 0:
            result.update(
                action="set_rate",
                suggested_change_percent=None,
                suggested_daily_rate_cents=cents(median_rate),
                confidence="low",
                reasons=["zero_daily_rate", "category_median_rate"],
            )
        else:
            result["reasons"] = ["zero_daily_rate", "no_category_benchmark"]
        return result
    usable = elasticity if elasticity and elasticity[0] < 0 else None
    if usable is None or share == 0:
        percent, reasons = directional(share, max_change)
        if elasticity and elasticity[0] >= 0:
            reasons = ["perverse_elasticity_ignored", *reasons]
        elif share == 0 and elasticity:
            reasons = ["elasticity_cannot_price_zero_demand", *reasons]
        result.update(
            action="increase" if percent > 0 else "decrease" if percent < 0 else "hold",
            suggested_change_percent=percent,
            suggested_daily_rate_cents=suggested_rate(rate, percent) if percent else rate,
            confidence="low",
            reasons=reasons,
        )
        return result
    mean, sample, source = usable
    used = max(mean, Fraction(-5))
    best = modelled(rate, share, used, sample, max_change)
    baseline, projected = rate * share, best.pop("_daily_exact")
    percent = int(best["change_percent"])
    reasons = [f"elasticity_from_{source}_history"]
    if used != mean:
        reasons.append("elasticity_capped_at_minus_5")
    if percent > 0:
        reasons.append("inelastic_demand" if used > -1 else "projected_revenue_gain")
    elif percent < 0:
        reasons.append("elastic_demand" if used < -1 else "projected_revenue_gain")
    else:
        reasons.append("current_rate_maximises_projected_revenue")
    result.update(
        action="increase" if percent > 0 else "decrease" if percent < 0 else "hold",
        suggested_change_percent=percent,
        suggested_daily_rate_cents=best["suggested_daily_rate_cents"],
        projected_utilization_percent=best["projected_utilization_percent"],
        baseline_projected_daily_revenue_cents=cents(baseline),
        projected_daily_revenue_cents=cents(projected),
        projected_gain_daily_cents=cents(projected - baseline),
        projected_gain_percent=_percent(projected - baseline, baseline),
        confidence="high"
        if source == "asset" and sample >= 3
        else "medium"
        if sample >= 2
        else "low",
        reasons=reasons,
        _baseline_exact=baseline,
        _projected_exact=projected,
    )
    return result
