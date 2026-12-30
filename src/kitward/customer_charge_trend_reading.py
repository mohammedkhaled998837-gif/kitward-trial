"""Customer charge trend reading: month decoration, trend, reasons."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_revenue_trend import _percent, _rounded
from kitward.scoped_trend_support import (
    money_decorate_fn,
    money_reasons,
    money_series_fit,
    peak_trough_months,
)

# Cumulative, change, trailing average and mix rates per month.
decorate = money_decorate_fn(
    "net",
    (
        ("credit_rate_percent", "credits_cents", "gross_cents"),
        ("friction_share_percent", "friction_cents", None),
        ("core_share_percent", "core_cents", None),
        ("average_charge_cents", None, "charge_count"),
        ("charges_per_rental", "charge_count", "rental_count"),
    ),
    share_always=True,
)


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum and halves for one monthly net series."""
    nets = [int(month["net_cents"]) for month in months]
    count = len(nets)
    active = [month for month in months if month["charge_count"]]
    mean, _mean_absolute, fitted_slope, fitted_intercept, direction = money_series_fit(
        nets, len(active)
    )
    slope = fitted_slope if fitted_slope is not None else Fraction(0)
    intercept = fitted_intercept if fitted_intercept is not None else Fraction(0)
    half = count // 2
    first, second = sum(nets[:half]), sum(nets[half:])
    first_friction = sum(int(m["friction_cents"]) for m in months[:half])
    second_friction = sum(int(m["friction_cents"]) for m in months[half:])
    first_share, second_share = _percent(first_friction, first), _percent(second_friction, second)
    peak, trough = peak_trough_months(months, active, "net_cents")
    return dict(
        direction=direction,
        slope_cents_per_month=_rounded(slope),
        intercept_cents=_rounded(intercept),
        mean_monthly_net_cents=_rounded(mean),
        active_month_count=len(active),
        first_half_net_cents=first if half else None,
        second_half_net_cents=second,
        momentum_cents=second - first if half else None,
        momentum_percent=(
            _rounded(Fraction((second - first) * 100, abs(first))) if half and first else None
        ),
        first_half_friction_share_percent=first_share if half else None,
        second_half_friction_share_percent=second_share,
        friction_share_change_points=(
            round(second_share - first_share, 2)
            if half and first_share is not None and second_share is not None
            else None
        ),
        peak_month=str(peak["month"]) if peak else None,
        trough_month=str(trough["month"]) if trough else None,
    )


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    gross, net = int(entry["gross_cents"]), int(entry["net_cents"])
    change = entry["friction_share_change_points"]
    return money_reasons(
        entry,
        (None, "declining_charges", "charge_count", "no_charges"),
        (net < 0, "negative_net"),
        (gross > 0 and int(entry["credits_cents"]) * 10 > gross, "credits_heavy"),
        (net > 0 and int(entry["friction_cents"]) * 4 > net, "friction_high"),
        (change is not None and change > 5, "friction_rising"),
        (bool(entry["damage_charge_count"]) and int(entry["damage_cents"]) > 0, "damage_charged"),
        (bool(entry["blocked"]), "blocked_customer"),
    )
