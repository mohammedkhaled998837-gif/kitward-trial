"""Demand patterns: when hires start and how long they run, exactly.

One read-only report over the cohort of ``confirmed`` and ``fulfilled``
reservations *starting* in a half-open window ``[starts_at, ends_at)``
-- drafts, cancelled and expired bookings are not demand, and a hire
that started before the window belongs to the earlier cohort however
long it runs into this one. Where the seasonality report buckets
booked seconds across the calendar, this report describes the shape
of incoming demand itself: the UTC hour and weekday hires start, how
long they run, how many assets they take, and what they were quoted.

Each reservation contributes its full duration, even when it ends
after the window, because the pattern being measured is the hire that
was asked for, not the slice of it inside the window. Asset-seconds
are duration times matching lines, so a two-asset hire for one day
demands two asset-days. Quoted cents are split evenly across all of a
reservation's lines -- truncating integer division, remainder cents
to the first line ordered by depot code then asset code, as in the
revenue breakdown -- so category and depot views, and filtered
totals, reconcile to the cent with the unfiltered quoted total.

With a category or depot filter, only matching lines count toward
lines, asset-seconds and quoted shares, and a reservation counts only
when it holds a matching line; its duration and start pattern are
still the reservation's own. Lines, asset-seconds and quoted cents
sum back to the same totals in every view -- start hour, start
weekday, duration band, category, depot; category and depot
reservation counts are distinct starts touching that entry, so a
hire spanning two categories counts once in each.
Shares and averages are exact rationals rounded half-up to two
decimals, ``None`` over a zero denominator rather than an invented
zero. Peak hour and weekday break ties to the earliest bucket, and
the modal duration band to the shortest band.

Business hours are 08:00 to 18:00 UTC, half-open, so an 18:00 start
is an evening start. Honest limits: start patterns are UTC, so a
depot several zones from Greenwich reads shifted; category and depot
are current register values, so reclassifying an asset moves its past
demand; quoted cents are the price agreed at booking, not revenue
collected. The window is capped at ten years.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.demand_patterns_cohort import cohort as _cohort
from kitward.demand_patterns_cohort import scoped as _scoped
from kitward.demand_patterns_support import BUSINESS_END_HOUR as _BUSINESS_END_HOUR
from kitward.demand_patterns_support import BUSINESS_START_HOUR as _BUSINESS_START_HOUR
from kitward.demand_patterns_support import DURATION_BANDS, WEEKDAY_NAMES, Instant
from kitward.demand_patterns_support import Bucket as _Bucket
from kitward.demand_patterns_support import average as _average
from kitward.demand_patterns_support import band_name as _band_name
from kitward.demand_patterns_support import instant as _instant
from kitward.demand_patterns_support import median as _median
from kitward.demand_patterns_support import peak as _peak
from kitward.demand_patterns_support import percent as _percent
from kitward.demand_patterns_support import register_rows as _register_rows
from kitward.demand_patterns_support import rounded as _rounded
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import category_depot_filters as _filters
from kitward.trend_support import require_window_cap

__all__ = [
    "DURATION_BANDS",
    "WEEKDAY_NAMES",
    "Instant",
    "demand_pattern_report",
    "demand_pattern_rows",
]


def demand_pattern_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
) -> dict[str, Any]:
    """Start-time and duration patterns of demand starting in a window.

    Read-only. Confirmed and fulfilled reservations starting in the
    half-open window are bucketed by UTC start hour, start weekday and
    duration band, and rolled up by category and depot; every view
    reconciles to the same totals. Unknown filter codes are refused,
    never read as empty.
    """
    starts = _instant(starts_at, field="starts_at")
    ends = _instant(ends_at, field="ends_at")
    require_window(starts, ends)
    require_window_cap(starts, ends)
    category, depot = _filters(store, category_code, depot_code)
    scoped = _scoped(_cohort(store, starts, ends), category, depot)

    totals = _Bucket()
    hours = [_Bucket() for _ in range(24)]
    weekdays = [_Bucket() for _ in range(7)]
    bands = {name: _Bucket() for name, _, _ in DURATION_BANDS}
    categories: dict[str, _Bucket] = {}
    depots: dict[str, _Bucket] = {}
    durations: list[int] = []
    assets: set[int] = set()
    customers: set[int] = set()
    weekend_starts = 0
    business_starts = 0
    for reservation in scoped:
        moment: datetime = reservation["starts_at"]
        totals.add(reservation)
        hours[moment.hour].add(reservation)
        weekdays[moment.weekday()].add(reservation)
        bands[_band_name(int(reservation["duration_seconds"]))].add(reservation)
        durations.append(int(reservation["duration_seconds"]))
        customers.add(int(reservation["customer_id"]))
        if moment.weekday() >= 5:
            weekend_starts += 1
        if _BUSINESS_START_HOUR <= moment.hour < _BUSINESS_END_HOUR:
            business_starts += 1
        for line in reservation["lines"]:
            assets.add(int(line["asset_id"]))
            single = {**reservation, "lines": [line]}
            categories.setdefault(str(line["category_code"]), _Bucket()).add(single)
            depots.setdefault(str(line["depot_code"]), _Bucket()).add(single)
    # Category/depot buckets counted reservations per line above; a
    # reservation is one start however many of its lines match, so
    # recount distinct starts per register entry.
    for buckets, key in ((categories, "category_code"), (depots, "depot_code")):
        seen: dict[str, set[int]] = {}
        for reservation in scoped:
            for line in reservation["lines"]:
                seen.setdefault(str(line[key]), set()).add(int(reservation["id"]))
        for code, bucket in buckets.items():
            bucket.reservations = len(seen.get(code, set()))

    peak_hour = _peak(hours)
    peak_weekday = _peak(weekdays)
    band_buckets = [bands[name] for name, _, _ in DURATION_BANDS]
    modal_band = _peak(band_buckets)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "depot_code": depot,
        "hours": [{"hour": hour, **bucket.row(totals)} for hour, bucket in enumerate(hours)],
        "weekdays": [
            {"weekday": day, "name": WEEKDAY_NAMES[day], **bucket.row(totals)}
            for day, bucket in enumerate(weekdays)
        ],
        "duration_bands": [
            {"band": name, **bands[name].row(totals)} for name, _, _ in DURATION_BANDS
        ],
        "by_category": _register_rows(store, "categories", "category_code", categories, totals),
        "by_depot": _register_rows(store, "depots", "depot_code", depots, totals),
        "peak_hour": peak_hour,
        "peak_weekday": WEEKDAY_NAMES[peak_weekday] if peak_weekday is not None else None,
        "modal_duration_band": (DURATION_BANDS[modal_band][0] if modal_band is not None else None),
        "totals": {
            "reservations": totals.reservations,
            "lines": totals.lines,
            "distinct_assets": len(assets),
            "distinct_customers": len(customers),
            "asset_seconds": totals.asset_seconds,
            "asset_days": _rounded(Fraction(totals.asset_seconds, 86400)),
            "quoted_cents": totals.quoted_cents,
            "average_duration_seconds": _average(sum(durations), len(durations)),
            "median_duration_seconds": _median(durations),
            "average_lines_per_reservation": _average(totals.lines, totals.reservations),
            "average_quoted_cents": _average(totals.quoted_cents, totals.reservations),
            "quoted_cents_per_asset_day": (
                _rounded(Fraction(totals.quoted_cents * 86400, totals.asset_seconds))
                if totals.asset_seconds > 0
                else None
            ),
            "weekend_starts": weekend_starts,
            "weekend_start_share_percent": _percent(weekend_starts, totals.reservations),
            "business_hours_starts": business_starts,
            "business_hours_start_share_percent": _percent(business_starts, totals.reservations),
        },
    }


def demand_pattern_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat dimension-tagged rows for CSV/table rendering."""
    views = (
        ("hour", "hours", "hour"),
        ("weekday", "weekdays", "weekday"),
        ("duration_band", "duration_bands", "band"),
        ("category", "by_category", "category_code"),
        ("depot", "by_depot", "depot_code"),
    )
    rows: list[dict[str, Any]] = []
    for dimension, field, key in views:
        entries = report.get(field) if isinstance(report, Mapping) else None
        if not isinstance(entries, list) or any(
            not isinstance(entry, Mapping) or key not in entry for entry in entries
        ):
            raise ValidationError("report is not a demand pattern report", code="bad_report")
        for entry in entries:
            rows.append(
                {
                    "dimension": dimension,
                    "bucket": entry[key],
                    "reservations": entry["reservations"],
                    "reservation_share_percent": entry["reservation_share_percent"],
                    "lines": entry["lines"],
                    "asset_seconds": entry["asset_seconds"],
                    "asset_seconds_share_percent": entry["asset_seconds_share_percent"],
                    "quoted_cents": entry["quoted_cents"],
                    "quoted_share_percent": entry["quoted_share_percent"],
                }
            )
    return rows
