"""Monthly reading layer for the kit revenue trend report.

Shared arithmetic lives in ``scoped_trend_support``; this module
names the kit revenue reading of it and shapes each month row.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.scoped_trend_support import (
    ChargeShareAccumulator,
    money_trend_fn,
    money_walk_fn,
    scoped_month_segments,
)
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

__all__ = [
    "CHARGE_KINDS",
    "MonthAccumulator",
    "month_row",
    "month_segments",
    "percent",
    "rounded",
    "trend",
    "walk",
]

CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")


def month_segments(start: datetime, end: datetime) -> list[dict[str, Any]]:
    """UTC month segments intersecting the half-open window."""
    return scoped_month_segments(start, end, include_seconds=False)


class MonthAccumulator(ChargeShareAccumulator):
    """Running exact cents for one kit (or the fleet) in one month."""

    charge_kinds = CHARGE_KINDS


def month_row(segment: Mapping[str, Any], acc: MonthAccumulator) -> dict[str, Any]:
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
        whole_kit_share_percent=percent(acc.whole_kit_net_cents, acc.net_cents),
        charge_count=len(acc.charge_ids),
        rental_count=len(acc.rental_ids),
        whole_kit_rentals=len(acc.whole_rental_ids),
        partial_rentals=len(acc.rental_ids - acc.whole_rental_ids),
    )
    for kind in CHARGE_KINDS:
        row[f"{kind}_cents"] = acc.by_kind[kind]
    return row


walk = money_walk_fn("net", percent)
trend = money_trend_fn(
    "net",
    "charge_count",
    streak_mode="longest",
    volatility_mode="decimal",
    momentum_percent=percent,
)
