"""Depot deposit trend reading: trend figures, month decoration and
deterministic reasons over the monthly custody movement the cohort
loader aggregates. Pure functions of the month rows; no store access.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_revenue_trend import _change_percent, _rounded
from kitward.scoped_trend_support import (
    money_decorate_fn,
    money_reasons,
    money_series_fit,
    peak_trough_months,
)

DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:  # slope/direction/momentum
    nets = [int(month["net_movement_cents"]) for month in months]
    count = len(nets)
    active = [m for m in months if m["deposit_count"] or m["refund_count"]]
    mean, _mean_absolute, slope, intercept, direction = money_series_fit(nets, len(active))
    half = count // 2
    first_half, second_half = sum(nets[:half]), sum(nets[half:])
    momentum = second_half - first_half if half else None
    variance = sum((Fraction(net) - mean) ** 2 for net in nets) / count
    volatility = round(math.sqrt(float(variance)), 2)
    peak, trough = peak_trough_months(months, active, "net_movement_cents")

    def streak(rising: bool) -> int:
        total = 0
        for index in range(count - 1, 0, -1):
            if nets[index] == nets[index - 1] or (nets[index] > nets[index - 1]) != rising:
                break
            total += 1
        return total

    return dict(
        active_month_count=len(active),
        direction=direction,
        first_active_month=active[0]["month"] if active else None,
        last_active_month=active[-1]["month"] if active else None,
        mean_monthly_net_movement_cents=_rounded(mean),
        annualised_run_rate_cents=_rounded(mean * 12),
        slope_cents_per_month=None if slope is None else _rounded(slope),
        intercept_cents=None if intercept is None else _rounded(intercept),
        first_half_month_count=half,
        second_half_month_count=count - half,
        first_half_net_movement_cents=first_half if half else None,
        second_half_net_movement_cents=second_half,
        momentum_cents=momentum,
        momentum_percent=None if momentum is None else _change_percent(momentum, first_half),
        volatility_cents=volatility,
        coefficient_of_variation_percent=(
            round(volatility * 100 / float(mean), 2) if mean > 0 else None
        ),
        peak_month=None if peak is None else peak["month"],
        peak_net_movement_cents=None if peak is None else int(peak["net_movement_cents"]),
        trough_month=None if trough is None else trough["month"],
        trough_net_movement_cents=None if trough is None else int(trough["net_movement_cents"]),
        growth_streak_months=streak(True),
        decline_streak_months=streak(False),
    )


decorate = money_decorate_fn(
    "net_movement",
    (("refund_rate_percent", "refunded_cents", "taken_cents"),),
    share_stem="taken",
    share_value_key="taken_cents",
)


def reasons(entry: Mapping[str, Any]) -> list[str]:  # deterministic, fixed order
    taken, refunded = int(entry["taken_cents"]), int(entry["refunded_cents"])
    active = bool(entry["deposit_count"] or entry["refund_count"])
    return money_reasons(
        entry,
        ("custody_growing", "custody_shrinking", None, "no_deposits"),
        (refunded > taken and refunded > 0, "refunds_exceed_taken"),
        (taken > 0 and refunded * 2 > taken, "refund_heavy"),
        (taken > 0 and not refunded, "zero_refunds"),
        (not entry["active"] and active, "inactive_depot_deposits"),
        empty_check=(not active, "no_deposits"),
        active=active,
    )
