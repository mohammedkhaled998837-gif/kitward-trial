"""Reading layer for the category booking trend.

Month views, the bookings-per-day trend (reusing the demand trend's
exact maths) and the deterministic reason flags live here; cohort
loading is in ``category_booking_trend_cohort`` and report assembly
in ``category_booking_trend``.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.category_booking_trend_cohort import STATUSES
from kitward.category_demand_trend import _percent, _rounded
from kitward.category_demand_trend_reading import bookings_trend as trend
from kitward.trend_support import growth_reasons as _growth_reasons

__all__ = [
    "average",
    "average_days",
    "month_view",
    "reasons",
    "trend",
]


def average(total: int, count: int) -> float | None:
    return _rounded(Fraction(total, count)) if count else None


def average_days(total_seconds: int, count: int) -> float | None:
    return _rounded(Fraction(total_seconds, count * 86400)) if count else None


def month_view(bucket: Mapping[str, Any], label: str, attributed: int) -> dict[str, Any]:
    statuses = bucket["statuses"]
    bookings = int(bucket["bookings"])
    converted = int(statuses["confirmed"]) + int(statuses["fulfilled"])
    view = dict(label=label, bookings=bookings, lines=int(bucket["lines"]))
    view.update(customers=len(bucket["customers"]), converted=converted)
    view.update({status: int(statuses[status]) for status in STATUSES})
    view.update(conversion_percent=_percent(converted, bookings))
    view.update(cancellation_percent=_percent(int(statuses["cancelled"]), bookings))
    view.update(share_percent=_percent(bookings, attributed))
    view.update(quoted_cents=int(bucket["quoted_cents"]))
    view.update(average_quoted_cents=average(int(bucket["quoted_cents"]), bookings))
    view.update(average_lead_days=average_days(int(bucket["lead_seconds"]), bookings))
    view.update(average_duration_days=average_days(int(bucket["duration_seconds"]), bookings))
    return view


def reasons(entry: Mapping[str, Any]) -> list[str]:
    if str(entry["direction"]) == "no_bookings":
        return ["no_bookings"]
    bookings = int(entry["bookings"])
    return _growth_reasons(
        entry,
        "bookings_growing",
        "bookings_declining",
        (bookings >= 4 and int(entry["cancelled"]) * 4 >= bookings, "high_cancellation"),
        (bookings >= 4 and int(entry["converted"]) * 2 < bookings, "low_conversion"),
    )
