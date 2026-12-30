"""Asset booking trend: is each machine being booked more, or less?

The demand trend reads hire seconds in the months the hires fall in.
This report answers the order-book question before it: over a window of
calendar months, is each asset being *booked* more often than it was --
bookings counted in the UTC month the reservation was created, whenever
the hire itself falls -- how fast, and is it gaining or losing fleet
share of new bookings while it does so. A machine whose order book is
drying up while utilisation still looks healthy is visible by name
months before the demand trend moves.

Every reservation created in the half-open window counts once per asset
on its lines, whatever its current status: the status split (draft,
confirmed, fulfilled, cancelled, expired) rides beside the count, so a
rise built on drafts, or cancellations eating the growth, is not
mistaken for firm demand. Booked seconds and quoted cents cover
confirmed and fulfilled bookings only, at full hire length and quoted
value -- booking volume, not clipped calendar time. Quoted cents split
evenly across a reservation's lines, remainder on the first line by
asset code, the house split rule, so in-scope shares sum to the fleet
quoted total exactly. Lead time and hire length average over the same
firm bookings; a booking created after its hire start keeps its
negative lead rather than being clamped away.

Trend is read on the monthly **rate** -- bookings per day of exposure
-- never raw counts, so February and partial edge months are not
punished for being short. The slope is an exact least-squares fit of
rate against month index; direction compares it with the
exposure-weighted mean rate: ``strong_growth`` at five percent of the
mean per month, ``growing`` at one percent, declines mirrored,
``stable`` between. Under three touched months is
``insufficient_data``; an asset booked not at all is ``no_bookings``.
Halves (an odd middle month in neither) give rate change and share
shift; momentum compares the last three months with the three before,
``None`` under six. A change against a zero earlier rate is ``None``,
never an invented infinity. Peak and trough read the rate, ties
earliest.

Every registered asset appears zero-filled, retired and lost included,
current status flagged as a reason. Depot and category are current
register values; the optional filters narrow the fleet itself, so
shares describe the filtered fleet. The window is capped at ten years;
``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_booking_trend_cohort import FIRM as _FIRM
from kitward.asset_booking_trend_cohort import STATUSES as _STATUSES
from kitward.asset_booking_trend_cohort import blank_month as _blank_month
from kitward.asset_booking_trend_cohort import bookings as _bookings
from kitward.asset_booking_trend_reading import reasons as _reasons
from kitward.asset_booking_trend_reading import trend as _trend
from kitward.category_demand_trend import (
    _moment,
    _month_segments,
    _percent,
)
from kitward.store import Store
from kitward.timeparse import require_window
from kitward.trend_support import complete_month_count as _complete_months
from kitward.trend_support import daily_rate as _daily_rate
from kitward.trend_support import direction_counts as _direction_counts
from kitward.trend_support import drop_exact as _drop_exact
from kitward.trend_support import finish_rate_report as _finish
from kitward.trend_support import month_customers as _month_customers
from kitward.trend_support import month_sums as _month_sums
from kitward.trend_support import per_count as _per_count
from kitward.trend_support import per_day as _per_day
from kitward.trend_support import rate_asset_single_fn as _single_fn
from kitward.trend_support import rate_entries as _rate_entries
from kitward.trend_support import rate_flat_rows_fn as _flat_rows_fn
from kitward.trend_support import rate_month_head as _month_head
from kitward.trend_support import rate_scaffold_fn as _scaffold_fn
from kitward.trend_support import seconds_days as _seconds_days
from kitward.trend_support import slope_extreme as _slope_extreme

Instant = datetime | str

DIRECTIONS = (
    "strong_growth",
    "growing",
    "stable",
    "declining",
    "strong_decline",
    "insufficient_data",
    "no_bookings",
)

__all__ = [
    "DIRECTIONS",
    "Instant",
    "asset_booking_trend",
    "asset_booking_trend_report",
    "asset_booking_trend_rows",
]


_scaffold = _scaffold_fn(
    lambda store, s: _bookings(store, s.starts, s.ends, s.month_index),
    _blank_month,
    moment_fn=_moment,
    require_window_fn=require_window,
    month_segments_fn=_month_segments,
    fleet_trend_fn=lambda s, fleet: _trend(
        [int(month["bookings"]) for month in fleet],
        s.exposure,
        [int(month["bookings"]) for month in fleet],
        s.labels,
    ),
)


def asset_booking_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Booking trend per asset over a window of calendar months.

    Read-only; every asset in scope zero-filled, ranked by bookings then
    code. ``limit`` caps the ranked list only.
    """
    scope, assets, booked, fleet_cohort, fleet_trend, _ = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit
    )
    segments, exposure, labels = scope.segments, scope.exposure, scope.labels
    fleet_bookings = [int(month["bookings"]) for month in fleet_cohort]
    fleet_total = sum(fleet_bookings)

    def build(asset: dict[str, Any], code: str, months: list[dict[str, Any]]) -> dict[str, Any]:
        counts = [int(month["bookings"]) for month in months]
        trend = _trend(counts, exposure, fleet_bookings, labels)
        firm = sum(int(month[status]) for month in months for status in _FIRM)
        booked_seconds = sum(int(month["booked_seconds"]) for month in months)
        quoted = sum(int(month["quoted_cents"]) for month in months)
        lead_seconds = sum(int(month["lead_seconds"]) for month in months)
        lost = sum(int(month[s]) for month in months for s in ("cancelled", "expired"))
        entry: dict[str, Any] = {**asset, "months_touched": len(segments)}
        entry.update(share_percent=_percent(trend["bookings"], fleet_total))
        entry.update({status: sum(int(m[status]) for m in months) for status in _STATUSES})
        entry.update(
            firm_bookings=firm,
            firm_percent=_percent(firm, trend["bookings"]),
            cancellation_percent=_percent(lost, trend["bookings"]),
            booked_seconds=booked_seconds,
            booked_days=_seconds_days(booked_seconds),
            quoted_cents=quoted,
            average_quoted_cents=_per_count(quoted, firm),
        )
        entry.update(
            average_hire_days=_per_day(booked_seconds, firm),
            average_lead_days=_per_day(lead_seconds, firm),
            customers=_month_customers(months),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                "bookings": counts[pos],
                **{status: int(months[pos][status]) for status in _STATUSES},
                "booked_seconds": int(months[pos]["booked_seconds"]),
                "booked_days": _seconds_days(int(months[pos]["booked_seconds"])),
                "quoted_cents": int(months[pos]["quoted_cents"]),
                "customers": len(months[pos]["customers"]),
                "rate": _daily_rate(counts[pos], exposure[pos]),
                "share_percent": _percent(counts[pos], fleet_bookings[pos]),
            }
            for pos in range(len(segments))
        ]
        return entry

    entries = _rate_entries(
        assets,
        booked,
        segments,
        _blank_month,
        build,
        _reasons,
        lambda entry: (-int(entry["bookings"]), str(entry["asset_code"])),
    )
    fastest = _slope_extreme(entries, "_exact_slope_share", segment_count=len(segments))
    steepest = _slope_extreme(
        entries, "_exact_slope_share", steepest=True, segment_count=len(segments)
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    _drop_exact(entries, "_exact_slope_share", "_exact_share_shift")
    fleet_months = []
    for pos in range(len(segments)):
        fleet_month = _month_head(scope, pos)
        fleet_month.update(
            bookings=fleet_bookings[pos],
            rate=_daily_rate(fleet_bookings[pos], exposure[pos]),
        )
        fleet_month.update(
            booked_seconds=sum(int(m[pos]["booked_seconds"]) for m in booked.values()),
            quoted_cents=sum(int(m[pos]["quoted_cents"]) for m in booked.values()),
        )
        fleet_months.append(fleet_month)
    totals: dict[str, Any] = {"bookings": fleet_total}
    totals.update(
        **_month_sums(entries, ("firm_bookings", "booked_seconds", "quoted_cents")),
        months_touched=len(segments),
    )
    totals.update(
        complete_months=_complete_months(scope),
        assets=len(assets),
        assets_with_bookings=sum(1 for e in entries if int(e["bookings"]) > 0),
        fleet_direction=fleet_trend["direction"],
    )
    totals.update(
        fleet_slope_bookings_per_day_per_month=fleet_trend["slope_bookings_per_day_per_month"],
        fleet_slope_percent_of_mean=fleet_trend["slope_percent_of_mean"],
        direction_counts=direction_counts,
        fastest_growing_asset=str(fastest["asset_code"]) if fastest else None,
        steepest_declining_asset=str(steepest["asset_code"]) if steepest else None,
    )
    return _finish(scope, fleet_months, entries, totals)


asset_booking_trend = _single_fn(asset_booking_trend_report, "fleet_bookings", "bookings")


asset_booking_trend_rows = _flat_rows_fn(
    "booking",
    "bookings",
    _STATUSES,
    "booked_days quoted_cents customers rate share_percent",
    customers=False,
    asset_first=True,
)
