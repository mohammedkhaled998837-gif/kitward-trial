"""Category revenue trend reading: trend, decoration and reason flags."""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.category_revenue_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.category_revenue_trend_support import change_percent as _change_percent
from kitward.category_revenue_trend_support import percent as _percent
from kitward.category_revenue_trend_support import rounded as _rounded
from kitward.scoped_trend_support import peak_trough_months

DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")

__all__ = ["DIRECTIONS", "decorate", "reasons", "trend"]


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum and volatility for one series."""
    nets = [int(month["net_cents"]) for month in months]
    count = len(nets)
    active = [month for month in months if month["charge_count"]]
    mean = Fraction(sum(nets), count)
    mean_absolute = Fraction(sum(abs(net) for net in nets), count)
    slope: Fraction | None = None
    if count >= 2:
        mean_index = Fraction(count - 1, 2)
        numerator = sum(
            ((Fraction(i) - mean_index) * (Fraction(net) - mean) for i, net in enumerate(nets)),
            Fraction(0),
        )
        denominator = sum(((Fraction(i) - mean_index) ** 2 for i in range(count)), Fraction(0))
        slope = numerator / denominator
    if len(active) < 2 or slope is None:
        direction = "insufficient_data"
    elif mean_absolute == 0 or abs(slope) <= mean_absolute / 20:
        direction = "stable"
    else:
        direction = "improving" if slope > 0 else "declining"
    half = count // 2
    first_half, second_half = sum(nets[:half]), sum(nets[half:])
    momentum = second_half - first_half if half else None
    variance = sum((Fraction(net) - mean) ** 2 for net in nets) / count
    volatility = round(math.sqrt(float(variance)), 2)
    peak, trough = peak_trough_months(months, active, "net_cents")
    return {
        "active_month_count": len(active),
        "mean_monthly_net_cents": _rounded(mean),
        "slope_cents_per_month": None if slope is None else _rounded(slope),
        "direction": direction,
        "first_half_month_count": half,
        "second_half_month_count": count - half,
        "first_half_net_cents": first_half if half else None,
        "second_half_net_cents": second_half,
        "momentum_cents": momentum,
        "momentum_percent": None if momentum is None else _change_percent(momentum, first_half),
        "volatility_cents": volatility,
        "coefficient_of_variation_percent": (
            round(volatility * 100 / float(mean), 2) if mean > 0 else None
        ),
        "peak_month": None if peak is None else peak["month"],
        "peak_net_cents": None if peak is None else int(peak["net_cents"]),
        "trough_month": None if trough is None else trough["month"],
        "trough_net_cents": None if trough is None else int(trough["net_cents"]),
    }


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside the figures, never instead of them."""
    gross, net = int(entry["gross_revenue_cents"]), int(entry["net_cents"])
    share_change = entry["share_change_points"]
    coefficient = entry["coefficient_of_variation_percent"]
    checks = (
        ("declining", entry["direction"] == "declining"),
        ("negative_net", net < 0),
        ("no_revenue", not entry["charge_count"]),
        ("credits_high", gross > 0 and int(entry["credits_cents"]) * 10 > gross),
        ("friction_high", net > 0 and int(entry["friction_cents"]) * 4 > net),
        ("share_falling", share_change is not None and share_change < -5),
        ("volatile", coefficient is not None and coefficient > 50),
        ("empty_category", not entry["asset_count"] and entry["category_code"] != _UNATTRIBUTED),
    )
    return [name for name, flagged in checks if flagged]


def decorate(
    entry: dict[str, Any],
    fleet_months: list[dict[str, Any]],
    *,
    total_net: int,
    fleet_first: int,
    fleet_second: int,
    half: int,
) -> None:
    """Cumulative/change/share walk per month, then the entry's derived
    figures, trend reading and reason flags, in place."""
    cumulative, previous = 0, None
    for index, month in enumerate(entry["months"]):
        net = int(month["net_cents"])
        cumulative += net
        month["cumulative_net_cents"] = cumulative
        month["change_cents"] = None if previous is None else net - previous
        month["change_percent"] = (
            None if previous is None else _change_percent(net - previous, previous)
        )
        fleet_net = int(fleet_months[index]["net_cents"])
        month["share_of_fleet_net_percent"] = _percent(net, fleet_net)
        month["credit_rate_percent"] = _percent(
            int(month["credits_cents"]), int(month["gross_revenue_cents"])
        )
        month["friction_share_percent"] = _percent(int(month["friction_cents"]), net)
        previous = net
    entry.update(trend(entry["months"]))
    entry["net_share_percent"] = _percent(int(entry["net_cents"]), total_net)
    assets = int(entry["asset_count"])
    entry["net_per_asset_cents"] = (
        None if not assets else _rounded(Fraction(int(entry["net_cents"]), assets))
    )
    first_share = _percent(int(entry["first_half_net_cents"] or 0), fleet_first)
    second_share = _percent(int(entry["second_half_net_cents"]), fleet_second)
    entry["first_half_share_percent"] = first_share if half else None
    entry["second_half_share_percent"] = second_share
    entry["share_change_points"] = (
        None
        if not half or first_share is None or second_share is None
        else round(second_share - first_share, 2)
    )
    entry["credit_rate_percent"] = _percent(
        int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
    )
    entry["friction_share_percent"] = _percent(
        int(entry["friction_cents"]), int(entry["net_cents"])
    )
    entry["reasons"] = reasons(entry)
