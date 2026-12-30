"""Support layer for late-return analytics.

Split from kitward.late_return_analytics at the support seam: the
window/limit/filter validation, the exact two-decimal presentation
figures, and the summary every grouping of the cohort shares. The
report module keeps the cohort filtering, the bucket/customer/month/
weekday assembly, and the public functions.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as DAY_SECONDS
from kitward.timeparse import MAX_MONTHS as MAX_MONTHS
from kitward.timeparse import WEEKDAYS as WEEKDAYS
from kitward.timeparse import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import clipped_months
from kitward.trend_support import median_values as median
from kitward.trend_support import percent as percent

# (name, minimum billable late days inclusive, maximum exclusive or None)
BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("on_time", 0, 1),
    ("days_1", 1, 2),
    ("days_2_to_3", 2, 4),
    ("days_4_to_7", 4, 8),
    ("days_8_to_14", 8, 15),
    ("days_15_plus", 15, None),
)


def mean(total: int, count: int) -> float | None:
    if count <= 0:
        return None
    return float(
        (Decimal(total) / Decimal(count)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )


def months(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
    """UTC calendar months intersecting ``[start, end)``, clipped."""
    return clipped_months(
        start,
        end,
        max_months=MAX_MONTHS,
        limit_message=f"window spans more than {MAX_MONTHS} months",
    )


def summarise(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """The figures every grouping of the cohort shares."""
    late = [entry for entry in entries if entry["late"]]
    return {
        "returned_count": len(entries),
        "late_count": len(late),
        "on_time_count": len(entries) - len(late),
        "within_grace_count": sum(1 for entry in entries if entry["within_grace"]),
        "late_rate_percent": percent(len(late), len(entries)),
        "total_late_days": sum(entry["late_days"] for entry in entries),
        "total_late_seconds": sum(entry["late_seconds"] for entry in entries),
        "mean_late_seconds": mean(sum(entry["late_seconds"] for entry in late), len(late)),
        "median_late_seconds": median([entry["late_seconds"] for entry in late]),
        "max_late_seconds": max((entry["late_seconds"] for entry in late), default=None),
        "max_late_days": max((entry["late_days"] for entry in late), default=None),
        "late_charged_cents": sum(entry["late_charged_cents"] for entry in entries),
        "late_expected_cents": sum(entry["late_expected_cents"] for entry in entries),
        "late_variance_cents": sum(
            entry["late_charged_cents"] - entry["late_expected_cents"] for entry in entries
        ),
    }


def grouped(
    entries: list[dict[str, Any]], key: str, *, zero_fill: list[str] | None = None
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {name: [] for name in zero_fill or []}
    for entry in entries:
        name = entry[key] if entry[key] is not None else "unattributed"
        groups.setdefault(str(name), []).append(entry)
    rows = []
    for name in sorted(groups):
        if not groups[name] and name == "unattributed":
            continue
        rows.append({key: name, **summarise(groups[name])})
    return rows
