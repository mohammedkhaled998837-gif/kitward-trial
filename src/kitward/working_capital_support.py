"""Working capital support: input checks and exact ratio shaping."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from kitward.trend_support import as_of_moment as moment  # noqa: F401  (re-exported)
from kitward.trend_support import two_decimals as two_decimals

Instant = datetime | str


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
    if exact >= Fraction(3, 2):
        return "strong"
    if exact >= 1:
        return "adequate"
    if exact >= Fraction(3, 4):
        return "tight"
    return "strained"
