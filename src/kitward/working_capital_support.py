"""Working capital support: input checks and exact ratio shaping."""

from __future__ import annotations

from fractions import Fraction

from kitward.timeparse import Instant as Instant
from kitward.trend_support import as_of_moment as moment
from kitward.trend_support import threshold_band
from kitward.trend_support import two_decimals as two_decimals

__all__ = ["Instant", "band", "moment", "ratio", "two_decimals"]


def ratio(part: int, total: int) -> float | None:
    if total <= 0:
        return None
    return two_decimals(Fraction(part, total))


def band(assets: int, liabilities: int) -> str:
    if assets == 0 and liabilities == 0:
        return "unrated"
    if liabilities == 0:
        return "strong"
    exact = Fraction(assets, liabilities)
    floors = ((Fraction(3, 2), "strong"), (1, "adequate"), (Fraction(3, 4), "tight"))
    return threshold_band(exact, floors, "strained")
