"""Customer deposit trend reading: decoration, trend and reason flags."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_revenue_trend import _change_percent, _percent, _rounded
from kitward.scoped_trend_support import money_reasons, money_series_fit, peak_trough_months

DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")

__all__ = ["DIRECTIONS", "decorate", "reasons", "trend"]


def decorate(months: list[dict[str, Any]], opening: int, scope_closings: list[int] | None) -> None:
    """Opening/closing custody, change and trailing flow per month."""
    closing = opening
    flows: list[int] = []
    for index, month in enumerate(months):
        flow = int(month["net_flow_cents"])
        flows.append(flow)
        month["opening_cents"] = closing
        closing += flow
        month.update(
            closing_cents=closing,
            change_percent=None
            if index == 0
            else _change_percent(flow, int(months[index - 1]["closing_cents"])),
            refund_rate_percent=_percent(int(month["refunded_cents"]), int(month["taken_cents"])),
            trailing_3m_average_net_flow_cents=_rounded(Fraction(sum(flows[-3:]), 3))
            if len(flows) >= 3
            else None,
        )
        if scope_closings is not None:
            month["share_of_scope_closing_percent"] = _percent(closing, scope_closings[index])


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope and direction of month-end closing custody."""
    closings = [int(month["closing_cents"]) for month in months]
    count = len(closings)
    active = [month for month in months if month["custody_event_count"]]
    mean, _mean_absolute, slope, intercept, direction = money_series_fit(closings, len(active))
    half = count // 2
    first = Fraction(sum(closings[:half]), half) if half else None
    second = Fraction(sum(closings[half:]), count - half)
    momentum = None if first is None else second - first
    peak, trough = peak_trough_months(months, active, "closing_cents")
    return dict(
        active_month_count=len(active),
        direction=direction,
        mean_monthly_closing_cents=_rounded(mean),
        slope_cents_per_month=None if slope is None else _rounded(slope),
        intercept_cents=None if intercept is None else _rounded(intercept),
        first_half_average_closing_cents=None if first is None else _rounded(first),
        second_half_average_closing_cents=_rounded(second),
        momentum_cents=None if momentum is None else _rounded(momentum),
        momentum_percent=_rounded(momentum * 100 / abs(first))
        if momentum is not None and first
        else None,
        peak_month=None if peak is None else peak["month"],
        peak_closing_cents=None if peak is None else int(peak["closing_cents"]),
        trough_month=None if trough is None else trough["month"],
        trough_closing_cents=None if trough is None else int(trough["closing_cents"]),
    )


def reasons(entry: Mapping[str, Any]) -> list[str]:
    return money_reasons(
        entry,
        ("custody_growing", None, "custody_event_count", "no_deposits"),
        (int(entry["refunded_cents"]) > int(entry["taken_cents"]), "refunds_exceed_taken"),
        (int(entry["closing_cents"]) < 0, "negative_custody"),
        (bool(entry["awaiting_refund_count"]), "awaiting_refund"),
        ((entry["share_of_scope_closing_percent"] or 0) > 50, "custody_concentrated"),
        (bool(entry["blocked"]), "blocked_customer"),
        empty_check=(
            not entry["custody_event_count"] and not entry["opening_cents"],
            "no_deposits",
        ),
    )
