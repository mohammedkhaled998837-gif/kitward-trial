"""Per-category entry shaping for the category booking trend report."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.category_booking_trend_cohort import STATUSES
from kitward.category_booking_trend_cohort import blank_month as _blank_month
from kitward.category_booking_trend_reading import average as _average
from kitward.category_booking_trend_reading import average_days as _average_days
from kitward.category_booking_trend_reading import month_view as _month_view
from kitward.category_booking_trend_reading import reasons as _reasons
from kitward.category_booking_trend_reading import trend as _trend
from kitward.category_demand_trend import _percent, _rounded


def category_entries(
    codes: list[str],
    by_category: dict[str, list[dict[str, Any]]],
    *,
    month_count: int,
    exposure: list[int],
    attributed: list[int],
    labels: list[str],
) -> list[dict[str, Any]]:
    """One shaped entry per registered category, ranked by bookings.

    Zero-filled, sorted by bookings then quoted cents then code, rank
    assigned; the exact slope keys stay on for fastest/steepest
    selection in the report.
    """
    entries: list[dict[str, Any]] = []
    for code in codes:
        buckets = by_category.get(code, [_blank_month() for _ in range(month_count)])
        counts = [int(bucket["bookings"]) for bucket in buckets]
        trend = _trend(counts, exposure, attributed, labels)
        statuses = {
            status: sum(int(bucket["statuses"][status]) for bucket in buckets)
            for status in STATUSES
        }
        converted = statuses["confirmed"] + statuses["fulfilled"]
        customers: set[int] = set()
        for bucket in buckets:
            customers |= bucket["customers"]

        def total(key: str, buckets: list[dict[str, Any]] = buckets) -> int:
            return sum(int(bucket[key]) for bucket in buckets)

        entry: dict[str, Any] = dict(category_code=code, months_touched=month_count)
        entry.update(share_percent=_percent(trend["bookings"], sum(attributed)))
        entry.update(lines=total("lines"), customers=len(customers), **statuses)
        entry.update(converted=converted)
        entry.update(conversion_percent=_percent(converted, trend["bookings"]))
        entry.update(cancellation_percent=_percent(statuses["cancelled"], trend["bookings"]))
        entry.update(quoted_cents=total("quoted_cents"))
        entry.update(converted_quoted_cents=total("converted_quoted_cents"))
        entry.update(draft_quoted_cents=total("draft_quoted_cents"))
        entry.update(lost_quoted_cents=total("lost_quoted_cents"))
        entry.update(average_lead_days=_average_days(total("lead_seconds"), trend["bookings"]))
        entry.update(
            average_duration_days=_average_days(total("duration_seconds"), trend["bookings"])
        )
        entry.update(trend)
        entry.update(
            months=[
                {
                    **_month_view(buckets[pos], labels[pos], attributed[pos]),
                    "rate": _rounded(Fraction(counts[pos] * 86400, exposure[pos]), "0.0001"),
                    **{
                        key: int(buckets[pos][key])
                        for key in (
                            "converted_quoted_cents",
                            "draft_quoted_cents",
                            "lost_quoted_cents",
                        )
                    },
                }
                for pos in range(month_count)
            ]
        )
        entry["average_quoted_cents"] = _average(entry["quoted_cents"], trend["bookings"])
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries.sort(
        key=lambda entry: (
            -int(entry["bookings"]),
            -int(entry["quoted_cents"]),
            str(entry["category_code"]),
        )
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return entries
