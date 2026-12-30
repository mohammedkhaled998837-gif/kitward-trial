"""Booking lead-time support: boundary checks and exact presentation.

The report module owns cohort loading and assembly; this layer owns
the shared definitions both sides of that seam need: the lead
buckets, the instant boundary check, and the exact two-decimal
half-up presentation of percentages, means and whole-second
statistics. Percentages are ``None`` when the denominator is zero:
a rate over no bookings is not zero percent, it is unknown.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward.trend_support import guarded_moment
from kitward.trend_support import percent as percent

Instant = datetime | str

DAY = 86400
MAX_LIMIT = 1000

# (name, minimum lead seconds inclusive, maximum exclusive or None)
BUCKETS: tuple[tuple[str, int | None, int | None], ...] = (
    ("negative", None, 0),
    ("under_24h", 0, DAY),
    ("days_1_to_6", DAY, 7 * DAY),
    ("days_7_to_13", 7 * DAY, 14 * DAY),
    ("days_14_to_29", 14 * DAY, 30 * DAY),
    ("days_30_plus", 30 * DAY, None),
)


moment = guarded_moment


def rounded(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def stats(values: list[int]) -> dict[str, Any]:
    """Exact summary of whole-second values.

    The median of an even count is the mean of the two middle values
    and can therefore end in ``.5`` seconds; it is reported as that
    exact figure, not rounded to a whole second. The 90th percentile
    uses the nearest-rank method: the value at rank
    ``ceil(0.9 * count)`` in ascending order. Means are two decimals,
    half-up. An empty set reports ``None`` figures, never zeros.
    """
    if not values:
        return {
            "count": 0,
            "total_seconds": 0,
            "min_seconds": None,
            "max_seconds": None,
            "mean_seconds": None,
            "mean_days": None,
            "median_seconds": None,
            "p90_seconds": None,
        }
    ordered = sorted(values)
    count = len(ordered)
    total = sum(ordered)
    middle = count // 2
    median: float = (
        float(ordered[middle]) if count % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    )
    # Nearest rank, computed in integers so 0.9 never floats.
    rank = -(-9 * count // 10)
    return {
        "count": count,
        "total_seconds": total,
        "min_seconds": ordered[0],
        "max_seconds": ordered[-1],
        "mean_seconds": rounded(Decimal(total) / Decimal(count)),
        "mean_days": rounded(Decimal(total) / Decimal(count * DAY)),
        "median_seconds": median,
        "p90_seconds": ordered[rank - 1],
    }


def bucket_name(lead_seconds: int) -> str:
    for name, minimum, maximum in BUCKETS:
        if (minimum is None or lead_seconds >= minimum) and (
            maximum is None or lead_seconds < maximum
        ):
            return name
    raise AssertionError("bucket ranges cover every lead")  # pragma: no cover
