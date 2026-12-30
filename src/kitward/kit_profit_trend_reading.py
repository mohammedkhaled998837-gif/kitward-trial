"""Kit profit trend reading: month segments, rows, walk and trend figures.

The monthly reading layer behind ``kit_profit_trend``: UTC month
segments intersecting the window, the per-month exact-cent
accumulator, the month row shaping, the cumulative walk, and the
slope/direction/momentum/volatility/streak reading of a kit's (or the
fleet's) monthly profit. Shared arithmetic lives in
``scoped_trend_support``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.kit_profitability import _percent
from kitward.scoped_trend_support import (
    ChargeShareAccumulator,
    money_trend_fn,
    money_walk_fn,
    scoped_month_segments,
)
from kitward.trend_support import rounded as rounded

__all__ = [
    "CHARGE_KINDS",
    "MonthAccumulator",
    "month_row",
    "month_segments",
    "rounded",
    "trend",
    "walk",
]

CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")


def month_segments(start: datetime, end: datetime) -> list[dict[str, Any]]:
    """UTC month segments intersecting the half-open window."""
    return scoped_month_segments(start, end, include_seconds=True)


class MonthAccumulator(ChargeShareAccumulator):
    """Running exact cents for one kit (or the fleet) in one month."""

    charge_kinds = CHARGE_KINDS

    def __init__(self) -> None:
        super().__init__()
        self.maintenance_cents = 0
        self.maintenance_orders = 0
        self.writeoff_cents = 0
        self.writeoff_ids: set[int] = set()

    @property
    def active(self) -> bool:
        return bool(self.charge_ids or self.maintenance_orders or self.writeoff_ids)


def month_row(
    segment: Mapping[str, Any], acc: MonthAccumulator, depreciation_cents: int
) -> dict[str, Any]:
    direct = acc.maintenance_cents + depreciation_cents + acc.writeoff_cents
    profit = acc.net_cents - direct
    row: dict[str, Any] = dict(
        month=segment["month"],
        month_start=segment["month_start"],
        month_end=segment["month_end"],
        complete=segment["complete"],
        gross_cents=acc.gross_cents,
        credits_cents=acc.credits_cents,
        net_cents=acc.net_cents,
        whole_kit_net_cents=acc.whole_kit_net_cents,
        partial_net_cents=acc.net_cents - acc.whole_kit_net_cents,
        whole_kit_share_percent=_percent(acc.whole_kit_net_cents, acc.net_cents),
        maintenance_cents=acc.maintenance_cents,
        maintenance_orders=acc.maintenance_orders,
        depreciation_cents=depreciation_cents,
        writeoff_cents=acc.writeoff_cents,
        direct_costs_cents=direct,
        profit_cents=profit,
        margin_percent=_percent(profit, acc.net_cents),
        charge_count=len(acc.charge_ids),
        rental_count=len(acc.rental_ids),
        whole_kit_rentals=len(acc.whole_rental_ids),
        partial_rentals=len(acc.rental_ids - acc.whole_rental_ids),
        writeoff_count=len(acc.writeoff_ids),
        active=acc.active,
    )
    for kind in CHARGE_KINDS:
        row[f"{kind}_cents"] = acc.by_kind[kind]
    return row


walk = money_walk_fn("profit", _percent)
trend = money_trend_fn(
    "profit",
    "active",
    streak_mode="longest",
    volatility_mode="decimal",
    momentum_percent=_percent,
    sign_counts="head",
)
