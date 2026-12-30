"""Support layer for the depot revenue trend: boundary checks and
exact presentation helpers shared by the report assembly.

The presentation and month-segmentation helpers are the shared trend
ones, re-exported under the names this report already uses; only the
instant check is local, because its refusal wording is this report's.
"""

from __future__ import annotations

from datetime import datetime

from kitward.scoped_trend_support import scoped_moment
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import month_segments as month_segments
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str
moment = scoped_moment
