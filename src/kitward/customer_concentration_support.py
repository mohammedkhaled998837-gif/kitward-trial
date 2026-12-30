"""Support helpers for the customer dependency concentration report.

Boundary checks (instants, the ranked-list limit) and the exact
presentation arithmetic -- shares, HHI, dependency bands -- shared
by the report assembly in :mod:`kitward.customer_concentration`.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from functools import partial
from typing import Any

from kitward.scoped_trend_support import scoped_moment
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded
from kitward.trend_support import threshold_band

Instant = datetime | str

TOP_COUNTS = (1, 3, 5)


moment = partial(scoped_moment, offset_name="a UTC offset")


def share(part: int, total: int) -> Fraction | None:
    return None if total <= 0 else Fraction(part, total)


def band(score: Fraction | None) -> str:
    if score is None:
        return "unrated"
    floors = ((50, "dominant"), (30, "high"), (20, "material"), (10, "moderate"))
    return threshold_band(score, floors, "low")


def dimension(values: list[int]) -> dict[str, Any]:
    """Concentration summary over non-negative per-customer values."""
    total = sum(values)
    ranked = sorted(values, reverse=True)
    active = sum(1 for value in values if value > 0)
    hhi: Fraction | None = None
    if total > 0:
        hhi = Fraction(sum(value * value for value in values) * 10000, total * total)
    top = {
        f"top_{count}_share_percent": percent(sum(ranked[:count]), total) for count in TOP_COUNTS
    }
    return {
        "total_cents": total,
        "active_customer_count": active,
        "hhi": None if hhi is None else rounded(hhi),
        "effective_customer_count": (None if hhi is None else rounded(Fraction(10000, 1) / hhi)),
        **top,
    }
