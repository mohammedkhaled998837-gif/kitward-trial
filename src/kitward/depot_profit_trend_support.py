"""Support layer for the depot profit trend: boundary checks and
exact presentation helpers shared by the report assembly.

The presentation and month-segmentation helpers are the shared trend
ones, re-exported under the names this report already uses; the
instant check and the profit band are this report's own.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from functools import partial

from kitward.scoped_trend_support import scoped_moment
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import month_segments as month_segments
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded
from kitward.trend_support import threshold_band

Instant = datetime | str


moment = partial(scoped_moment, type_name="an aware datetime or ISO text")


def band(net: int, operating: int) -> str:
    if net <= 0:
        return "no_revenue"
    margin = Fraction(operating, net)
    floors = ((Fraction(1, 4), "strong"), (Fraction(1, 10), "healthy"))
    if margin > 0:
        return threshold_band(margin, floors, "thin")
    return "break_even" if margin == 0 else "loss_making"
