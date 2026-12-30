"""Asset profit trend reading: depreciation model and trend figures."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.timeparse import parse_instant
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import cumulative_change_walk as _walk
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded
from kitward.trend_support import series_trend_fn as _series_trend_fn

DAY_SECONDS = 86_400
RENTABLE = ("available", "maintenance")


def depreciation(asset: Mapping[str, Any], segments: list[dict[str, Any]], life: int) -> list[int]:
    if str(asset["status"]) not in RENTABLE:
        return [0] * len(segments)
    created = parse_instant(str(asset["created_at"]), field="created_at")
    replacement, life_seconds = int(asset["replacement_cents"]), life * 365 * DAY_SECONDS
    exact = [
        Fraction(
            replacement * max(0, int((s["_end"] - max(s["_start"], created)).total_seconds())),
            life_seconds,
        )
        for s in segments
    ]
    total_exact = sum(exact, Fraction(0))
    total = (total_exact.numerator * 2 + total_exact.denominator) // (2 * total_exact.denominator)
    cents = [value.numerator // value.denominator for value in exact]
    order = sorted(range(len(exact)), key=lambda i: (-(exact[i] - cents[i]), i))
    for index in order[: total - sum(cents)]:
        cents[index] += 1
    return cents


trend = _series_trend_fn(
    value_key="profit_cents",
    count_key="charge_count",
    active_keys=("maintenance_order_count", "writeoff_count"),
    label="profit",
    annualised=False,
    up_label="improving",
)


def finish_months(months: list[dict[str, Any]], fleet: list[dict[str, Any]] | None) -> None:
    def tail(index: int, month: dict[str, Any], profit: int) -> dict[str, Any]:
        figures: dict[str, Any] = {
            "margin_percent": percent(profit, int(month["net_revenue_cents"])),
            "operating_margin_percent": percent(
                int(month["operating_profit_cents"]), int(month["net_revenue_cents"])
            ),
        }
        if fleet is not None:
            figures["share_of_fleet_profit_percent"] = percent(
                profit, int(fleet[index]["profit_cents"])
            )
        return figures

    _walk(
        months,
        value_key="profit_cents",
        cumulative_key="cumulative_profit_cents",
        tail=tail,
    )
