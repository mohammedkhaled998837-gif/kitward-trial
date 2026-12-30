"""Asset charge trend cohort loading: monthly shares and reconciliation."""

from __future__ import annotations

from typing import Any

from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import charge_aggregates_fn as _aggregates_fn

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
SUM_KEYS = (
    "gross_charges_cents",
    "credits_cents",
    "net_charges_cents",
    "rental_cents",
    "extras_cents",
    "charge_count",
    "positive_count",
    "negative_count",
    "zero_count",
)


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count", "customer_count"))


def add_share(month: dict[str, Any], kind: str, share: int) -> None:
    if share > 0:
        month["gross_charges_cents"] += share
        month["positive_count"] += 1
    elif share < 0:
        month["credits_cents"] += -share
        month["negative_count"] += 1
    else:
        month["zero_count"] += 1
    month["net_charges_cents"] += share
    month["rental_cents" if kind == "rental" else "extras_cents"] += share
    month["charge_count"] += 1


aggregates = _aggregates_fn(
    blank_month,
    SUM_KEYS,
    KINDS,
    add_share,
    "kinds",
    "kind_counts",
    track_customers=True,
    count_kinds=True,
)
