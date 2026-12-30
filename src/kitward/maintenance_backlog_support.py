"""Maintenance backlog support: validation, buckets and scoring bands.

Split from :mod:`kitward.maintenance_backlog` at the support seam:
the boundary checks, waiting-age buckets, priority bands and exact
presentation helpers the backlog report is assembled from.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from kitward.asset_report_support import evaluation_instant as evaluation_instant
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.validation import bounded_whole as bounded_int  # noqa: F401  (re-exported)
from kitward.validation import require_code

Instant = datetime | str

BUCKETS = ("days_0_7", "days_8_30", "days_31_60", "days_61_90", "days_over_90")
STATES = (
    "scheduled_upcoming",
    "scheduled_overdue",
    "in_progress",
    "in_progress_overrun",
)
BANDS = ("critical", "high", "normal", "low")
STATE_POINTS = {
    "scheduled_upcoming": 0,
    "scheduled_overdue": 30,
    "in_progress": 10,
    "in_progress_overrun": 40,
}
SECONDS_PER_DAY = 86400


def bucket(age_days: int) -> str:
    if age_days <= 7:
        return "days_0_7"
    if age_days <= 30:
        return "days_8_30"
    if age_days <= 60:
        return "days_31_60"
    if age_days <= 90:
        return "days_61_90"
    return "days_over_90"


def band(score: int) -> str:
    if score >= 80:
        return "critical"
    if score >= 50:
        return "high"
    if score >= 25:
        return "normal"
    return "low"


def two_decimals(value: Fraction) -> float:
    scaled = value * 100
    whole = scaled.numerator // scaled.denominator
    if scaled - whole >= Fraction(1, 2):
        whole += 1
    return whole / 100


def filter_code(
    store: Store, value: str | None, *, field: str, table: str, code: str
) -> str | None:
    if value is None:
        return None
    cleaned = require_code(value, field=field)
    row = store.fetch_one(f"SELECT code FROM {table} WHERE code = ?", (cleaned,))  # noqa: S608
    if row is None:
        raise NotFoundError(f"no {field.removesuffix('_code')} with code {cleaned!r}", code=code)
    return cleaned
