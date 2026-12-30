"""Asset deposit trend reading: trend fit, decoration and flags."""

from __future__ import annotations

from typing import Any

from kitward.trend_support import change_percent as _change_percent
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import percent as _percent
from kitward.trend_support import series_trend_fn as _series_trend_fn
from kitward.trend_support import trailing_3m_average as _trailing

trend = _series_trend_fn(value_key="taken_cents", count_key="deposit_checkout_count", label="taken")


def decorate(months: list[dict[str, Any]], opening: int, scope_taken: list[int] | None) -> None:
    """Cumulative flow, custody balance, rates and trailing average."""
    cumulative, previous = 0, None
    seen: list[int] = []
    for index, month in enumerate(months):
        taken = int(month["taken_cents"])
        seen.append(taken)
        cumulative += int(month["net_custody_cents"])
        month.update(
            cumulative_net_custody_cents=cumulative,
            custody_balance_cents=opening + cumulative,
            change_cents=None if previous is None else taken - previous,
            change_percent=(
                None if previous is None else _change_percent(taken - previous, previous)
            ),
            refund_rate_percent=_percent(int(month["refunded_cents"]), taken),
            coverage_percent=_percent(taken, int(month["required_cents"])),
            trailing_3m_average_taken_cents=_trailing(seen),
        )
        if scope_taken is not None:
            month["share_of_scope_taken_percent"] = _percent(taken, scope_taken[index])
        previous = taken


reasons = _reasons_fn(
    (
        "deposit_checkout_count",
        "custody_taken_growing",
        "custody_taken_declining",
        "no_deposits_taken",
    ),
    lambda e: (
        (int(e["refunded_cents"]) > int(e["taken_cents"]), "refunds_exceed_taken"),
        (int(e["taken_cents"]) < int(e["required_cents"]), "under_held"),
        (int(e["closing_custody_cents"]) < 0, "over_refunded"),
        (int(e["closing_custody_cents"]) > 0, "custody_still_held"),
    ),
    "deposits_after_retirement",
)
