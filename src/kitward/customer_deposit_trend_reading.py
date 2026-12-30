"""Customer deposit trend reading: decoration, trend and reason flags."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_revenue_trend import _change_percent, _percent, _rounded
from kitward.scoped_trend_support import closing_trend, money_reasons
from kitward.trend_support import MONEY_DIRECTIONS as DIRECTIONS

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
    return closing_trend(months, "custody_event_count")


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
