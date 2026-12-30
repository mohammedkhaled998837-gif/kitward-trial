"""Asset balance trend reading: trend fit, decoration and flags."""

from __future__ import annotations

from typing import Any

from kitward.trend_support import change_percent as _change_percent
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import percent as _percent
from kitward.trend_support import series_trend_fn as _series_trend_fn
from kitward.trend_support import trailing_3m_average as _trailing

trend = _series_trend_fn(
    value_key="closing_balance_cents",
    count_key="event_count",
    label="closing_balance",
    annualised=False,
)


def decorate(months: list[dict[str, Any]], opening: int, scope_closing: list[int] | None) -> None:
    """Opening/closing balance, change, rates and trailing average."""
    balance = opening
    closings: list[int] = []
    for index, month in enumerate(months):
        month_opening = balance
        balance += int(month["net_change_cents"])
        closings.append(balance)
        settled = int(month["payments_cents"]) + int(month["writeoffs_cents"])
        month.update(
            opening_balance_cents=month_opening,
            closing_balance_cents=balance,
            change_cents=int(month["net_change_cents"]),
            change_percent=_change_percent(int(month["net_change_cents"]), month_opening),
            settlement_rate_percent=_percent(
                settled - int(month["refunds_cents"]), int(month["charges_cents"])
            ),
            trailing_3m_average_closing_balance_cents=_trailing(closings),
        )
        if scope_closing is not None:
            month["share_of_scope_closing_balance_percent"] = _percent(
                balance, scope_closing[index]
            )


reasons = _reasons_fn(
    ("event_count", "balance_growing", "balance_declining", "no_balance_activity"),
    lambda e: (
        (int(e["closing_balance_cents"]) > 0, "outstanding_balance"),
        (int(e["closing_balance_cents"]) < 0, "in_credit"),
        (not e["closing_balance_cents"] and bool(e["event_count"]), "settled_in_full"),
        (bool(e["writeoffs_cents"]), "writeoffs_present"),
    ),
    "balance_after_retirement",
)
