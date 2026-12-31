"""Maintenance backlog support: validation, buckets and scoring bands.

Split from :mod:`kitward.maintenance_backlog` at the support seam:
the boundary checks, waiting-age buckets, priority bands and exact
presentation helpers the backlog report is assembled from.
"""

from __future__ import annotations

from fractions import Fraction

from kitward.asset_report_support import age_bucket
from kitward.asset_report_support import evaluation_instant as evaluation_instant
from kitward.timeparse import Instant as Instant
from kitward.trend_support import threshold_band
from kitward.validation import bounded_whole as bounded_int  # noqa: F401  (re-exported)

bucket = age_bucket

BUCKETS = ("days_0_7", "days_8_30", "days_31_60", "days_61_90", "days_over_90")
STATES = ("scheduled_upcoming", "scheduled_overdue", "in_progress", "in_progress_overrun")
BANDS = ("critical", "high", "normal", "low")
STATE_POINTS = {
    "scheduled_upcoming": 0,
    "scheduled_overdue": 30,
    "in_progress": 10,
    "in_progress_overrun": 40,
}


def band(score: int) -> str:
    floors = ((80, "critical"), (50, "high"), (25, "normal"))
    return threshold_band(Fraction(score), floors, "low")
