"""Seasonality index by calendar month and weekday, exactly.

One read-only report over a half-open window ``[starts_at, ends_at)``
answering how demand and revenue distribute across the calendar, and
how strong each month or weekday is relative to the window's own
average. Two measures are bucketed two ways, and every view reconciles
to the same totals to the second and the cent.

**Booked time** is the merged overlap of ``confirmed`` and
``fulfilled`` reservation lines clipped to the window -- drafts,
cancelled and expired bookings never count, and overlapping lines on
one asset merge so an asset is never booked twice in the same second.
Each booked second is attributed to the UTC calendar month and weekday
it falls in, splitting intervals at UTC midnights, so a hire crossing
a month end contributes to both months exactly.

**Revenue** is net charges (all kinds, credits negative) attributed
whole to the month and weekday the charge was created in, matching the
revenue report's window rule. With a category or depot filter, each
charge is split evenly across its rental's lines -- truncating integer
division, remainder cents sign-carrying to the first line ordered by
depot code then asset code, as in the revenue breakdown -- and only
the matching lines' shares count, so filtered views still sum back
exactly. A rental with no lines counts only in the unfiltered view.

The **seasonality index** compares a bucket's daily rate with the
window's daily rate: ``100`` is an exactly average month or weekday,
``150`` runs half again as strong per day, ``50`` half as strong.
Exposure is the exact number of window seconds falling in the bucket,
so a short February and a 31-day January compare fairly, and a bucket
the window never touches reports ``None`` rather than an invented
zero. The index is likewise ``None`` when the window total is not
positive. Indices and shares are exact rationals rounded half-up to
two decimals. Peak and trough name the strongest and weakest exposed
buckets by booked index, ties to the earliest month or weekday.

Honest limits: one window is one sample, so a single busy March reads
as seasonality whether or not it repeats; category and depot are
current register values, so reclassifying an asset moves its past
booked time and revenue shares. The window is capped at ten years so
day-splitting stays bounded.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.seasonality_loading import Buckets as _Buckets
from kitward.seasonality_loading import booked_intervals as _booked_intervals
from kitward.seasonality_loading import revenue as _revenue
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import category_depot_filters as _filters
from kitward.trend_support import moment as _instant
from kitward.trend_support import percent as _percent
from kitward.trend_support import require_window_cap
from kitward.trend_support import rounded as _rounded

Instant = datetime | str

__all__ = [
    "MONTH_NAMES",
    "WEEKDAY_NAMES",
    "Instant",
    "seasonality_report",
    "seasonality_rows",
]

MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def _index(bucket: int, exposure: int, total: int, window_seconds: int) -> float | None:
    """Daily-rate index: 100 is the window average, ``None`` undefined.

    Undefined when the bucket has no exposure in the window or the
    window total is not positive, so an untouched December and an
    empty fleet both say so instead of reading as zero demand.
    """
    if exposure <= 0 or total <= 0:
        return None
    return _rounded(Fraction(bucket * window_seconds * 100, exposure * total))


def _bucket_rows(
    names: tuple[str, ...],
    booked: list[int],
    revenue: list[int],
    exposure: list[int],
    *,
    total_booked: int,
    total_revenue: int,
    window_seconds: int,
    key: str,
) -> list[dict[str, Any]]:
    rows = []
    for position, name in enumerate(names):
        rows.append(
            {
                key: position + 1 if key == "month" else position,
                "name": name,
                "exposure_seconds": exposure[position],
                "exposure_days": _rounded(Fraction(exposure[position], 86400)),
                "booked_seconds": booked[position],
                "booked_share_percent": _percent(booked[position], total_booked),
                "booked_index": _index(
                    booked[position], exposure[position], total_booked, window_seconds
                ),
                "revenue_cents": revenue[position],
                "revenue_share_percent": _percent(revenue[position], total_revenue),
                "revenue_index": _index(
                    revenue[position], exposure[position], total_revenue, window_seconds
                ),
            }
        )
    return rows


def _peak_trough(rows: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """Strongest/weakest exposed bucket by exact daily booked rate.

    Compared on exact rationals, not the rounded index, so two buckets
    displaying the same index still rank by their true rate; ties keep
    the earliest bucket.
    """
    exposed = [row for row in rows if row["exposure_seconds"] > 0]
    if not exposed or sum(int(row["booked_seconds"]) for row in exposed) <= 0:
        return None, None
    rates = [
        (Fraction(int(row["booked_seconds"]), int(row["exposure_seconds"])), str(row["name"]))
        for row in exposed
    ]
    peak = max(rates, key=lambda entry: entry[0])[1]
    trough = min(rates, key=lambda entry: entry[0])[1]
    return peak, trough


def seasonality_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
) -> dict[str, Any]:
    """Month and weekday seasonality indices over a half-open window.

    Read-only. Every calendar month and weekday appears, zero-filled,
    with exact exposure, booked seconds, net revenue cents, shares and
    daily-rate indices; month and weekday views reconcile to the same
    totals. Unknown filter codes are refused, never read as empty.
    """
    starts = _instant(starts_at, field="starts_at")
    ends = _instant(ends_at, field="ends_at")
    require_window(starts, ends)
    require_window_cap(starts, ends)
    category, depot = _filters(store, category_code, depot_code)
    window_seconds = int((ends - starts).total_seconds())

    buckets = _Buckets()
    buckets.add_exposure(starts, ends)
    for interval_start, interval_end in _booked_intervals(store, starts, ends, category, depot):
        buckets.add_booked(interval_start, interval_end)
    _revenue(store, buckets, starts, ends, category, depot)

    total_booked = sum(buckets.month_booked)
    total_revenue = sum(buckets.month_revenue)
    months = _bucket_rows(
        MONTH_NAMES,
        buckets.month_booked,
        buckets.month_revenue,
        buckets.month_exposure,
        total_booked=total_booked,
        total_revenue=total_revenue,
        window_seconds=window_seconds,
        key="month",
    )
    weekdays = _bucket_rows(
        WEEKDAY_NAMES,
        buckets.weekday_booked,
        buckets.weekday_revenue,
        buckets.weekday_exposure,
        total_booked=total_booked,
        total_revenue=total_revenue,
        window_seconds=window_seconds,
        key="weekday",
    )
    peak_month, trough_month = _peak_trough(months)
    peak_weekday, trough_weekday = _peak_trough(weekdays)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "depot_code": depot,
        "window_seconds": window_seconds,
        "months": months,
        "weekdays": weekdays,
        "peak_month": peak_month,
        "trough_month": trough_month,
        "peak_weekday": peak_weekday,
        "trough_weekday": trough_weekday,
        "totals": {
            "booked_seconds": total_booked,
            "revenue_cents": total_revenue,
            "booked_seconds_per_day": _rounded(Fraction(total_booked, 1) * 86400 / window_seconds),
            "revenue_cents_per_day": _rounded(Fraction(total_revenue, 1) * 86400 / window_seconds),
        },
    }


def seasonality_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat month and weekday rows for CSV/table rendering."""
    months = report.get("months") if isinstance(report, Mapping) else None
    weekdays = report.get("weekdays") if isinstance(report, Mapping) else None
    if (
        not isinstance(months, list)
        or not isinstance(weekdays, list)
        or any(not isinstance(entry, Mapping) or "month" not in entry for entry in months)
        or any(not isinstance(entry, Mapping) or "weekday" not in entry for entry in weekdays)
    ):
        raise ValidationError("report is not a seasonality report", code="bad_report")
    fields = (
        "name",
        "exposure_seconds",
        "exposure_days",
        "booked_seconds",
        "booked_share_percent",
        "booked_index",
        "revenue_cents",
        "revenue_share_percent",
        "revenue_index",
    )
    rows = []
    for dimension, entries, key in (("month", months, "month"), ("weekday", weekdays, "weekday")):
        for entry in entries:
            rows.append(
                {"dimension": dimension, "bucket": entry[key], **{f: entry[f] for f in fields}}
            )
    return rows
