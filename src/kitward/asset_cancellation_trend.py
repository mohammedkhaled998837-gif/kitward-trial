"""Asset cancellation trend: is each machine losing more of its bookings?

The booking trend counts how often each asset is booked, and the
cancellation report reads one creation cohort in aggregate. This joins
the two per machine: over calendar months, what share of each asset's
bookings -- counted in the UTC month the reservation was created,
whenever the hire falls -- ended cancelled or expired, and is that
share rising or falling, with released hire time and quoted value
beside the rate. Every reservation created in the half-open window
counts once per asset line, whatever its status, so lost (cancelled
plus expired) over all bookings has an honest denominator; drafts stay
in it, shown separately. Lost quoted cents split evenly across lines,
remainder on the first by asset code, the house split rule. Released
seconds are the full hire length of lost bookings, per line.

Notice comes from the earliest ``reservation.cancelled`` audit row:
hire start less that instant, negative after the start; no audit row
is ``unknown_notice``, never an invented instant, and expired bookings
are not judged for notice. Short notice is under forty-eight hours.
Trend reads the monthly rate in percentage points over booked months
only -- a month with no bookings has no rate, never zero percent --
with an exact least-squares slope against calendar month index, so
gaps count: ``strong_worsening`` at five points a month, ``worsening``
at one, improvements mirrored, ``stable`` between, under three booked
months ``insufficient_data``, never booked ``no_bookings``. Halves and
momentum pool lost over bookings. Every asset appears zero-filled,
retired and lost included; depot/category are current register values
and the filters narrow the fleet itself. Ten-year cap; ``limit`` caps
the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend_cohort import (
    LOST as _LOST,
)
from kitward.asset_cancellation_trend_cohort import (
    SHORT_NOTICE_SECONDS as _SHORT_NOTICE_SECONDS,
)
from kitward.asset_cancellation_trend_cohort import (
    STATUSES as _STATUSES,
)
from kitward.asset_cancellation_trend_cohort import (
    blank_month as _blank_month,
)
from kitward.asset_cancellation_trend_cohort import (
    cohort as _cohort,
)
from kitward.asset_cancellation_trend_reading import reasons as _reasons
from kitward.asset_cancellation_trend_reading import slope as _slope
from kitward.asset_cancellation_trend_reading import total as _total
from kitward.asset_cancellation_trend_reading import trend as _trend
from kitward.category_demand_trend import (
    _moment,
    _month_segments,
    _percent,
)
from kitward.store import Store
from kitward.timeparse import require_window
from kitward.trend_support import finish_rate_report as _finish
from kitward.trend_support import month_customers as _month_customers
from kitward.trend_support import month_ints as _month_ints
from kitward.trend_support import month_sums as _month_sums
from kitward.trend_support import per_day as _per_day
from kitward.trend_support import rate_asset_single_fn as _single_fn
from kitward.trend_support import rate_assets as _assets
from kitward.trend_support import rate_entries as _rate_entries
from kitward.trend_support import rate_extremes as _extremes
from kitward.trend_support import rate_flat_rows_fn as _flat_rows_fn
from kitward.trend_support import rate_month_head as _month_head
from kitward.trend_support import rate_scaffold_fn as _scaffold_fn
from kitward.trend_support import rate_totals_tail as _totals_tail
from kitward.trend_support import register_filter_code as _filter_code
from kitward.trend_support import seconds_days as _seconds_days

Instant = datetime | str

DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improvement",
    "insufficient_data",
    "no_bookings",
)

__all__ = [
    "DIRECTIONS",
    "_LOST",
    "_SHORT_NOTICE_SECONDS",
    "_STATUSES",
    "Instant",
    "_assets",
    "_blank_month",
    "_cohort",
    "_filter_code",
    "_slope",
    "_total",
    "_trend",
    "asset_cancellation_trend",
    "asset_cancellation_trend_report",
    "asset_cancellation_trend_rows",
]


_scaffold = _scaffold_fn(
    lambda store, s: _cohort(store, s.starts, s.ends, s.month_index),
    _blank_month,
    _trend,
    moment_fn=_moment,
    require_window_fn=require_window,
    month_segments_fn=_month_segments,
)


def asset_cancellation_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Cancellation trend per asset; read-only, zero-filled, ranked by lost."""
    scope, assets, cohort, fleet_months, fleet_trend, _ = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit
    )
    segments, labels = scope.segments, scope.labels

    def build(asset: dict[str, Any], code: str, months: list[dict[str, Any]]) -> dict[str, Any]:
        trend = _trend(months, labels)
        released, known = _total(months, "released_seconds"), _total(months, "notice_known")
        entry: dict[str, Any] = {**asset, "months_touched": len(segments)}
        entry.update({status: _total(months, status) for status in _STATUSES})
        entry.update(
            share_of_lost_percent=_percent(trend["lost"], fleet_trend["lost"]),
            released_seconds=released,
            released_days=_seconds_days(released),
            quoted_lost_cents=_total(months, "quoted_lost_cents"),
            notice_known=known,
            short_notice=_total(months, "short_notice"),
            unknown_notice=_total(months, "unknown_notice"),
            average_notice_days=_per_day(_total(months, "notice_seconds"), known),
            customers=_month_customers(months),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                "bookings": int(months[pos]["bookings"]),
                **{status: int(months[pos][status]) for status in _STATUSES},
                "lost": sum(int(months[pos][s]) for s in _LOST),
                "cancellation_rate_percent": _percent(
                    sum(int(months[pos][s]) for s in _LOST), int(months[pos]["bookings"])
                ),
                "released_days": _seconds_days(int(months[pos]["released_seconds"])),
                **_month_ints(months[pos], "quoted_lost_cents short_notice unknown_notice"),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(len(segments))
        ]
        return entry

    entries = _rate_entries(
        assets,
        cohort,
        segments,
        _blank_month,
        build,
        _reasons,
        lambda entry: (-int(entry["lost"]), -int(entry["bookings"]), entry["asset_code"]),
    )
    extremes = _extremes(entries, DIRECTIONS, "lost")
    months = [
        {
            **_month_head(scope, pos),
            "bookings": int(fleet_months[pos]["bookings"]),
            "lost": sum(int(fleet_months[pos][s]) for s in _LOST),
            "cancellation_rate_percent": _percent(
                sum(int(fleet_months[pos][s]) for s in _LOST),
                int(fleet_months[pos]["bookings"]),
            ),
            **_month_ints(fleet_months[pos], "released_seconds quoted_lost_cents"),
        }
        for pos in range(len(segments))
    ]
    return _finish(
        scope,
        months,
        entries,
        {
            "bookings": fleet_trend["bookings"],
            "lost": fleet_trend["lost"],
            **_month_sums(entries, ("cancelled", "expired")),
            "cancellation_rate_percent": fleet_trend["cancellation_rate_percent"],
            **_month_sums(entries, ("released_seconds", "quoted_lost_cents", "unknown_notice")),
            **_totals_tail(
                scope,
                assets,
                entries,
                fleet_trend,
                extremes,
                "lost",
                "assets_with_cancellations",
            ),
        },
    )


asset_cancellation_trend = _single_fn(asset_cancellation_trend_report, "fleet_lost", "lost")


asset_cancellation_trend_rows = _flat_rows_fn(
    "cancellation",
    "bookings cancelled expired lost cancellation_rate_percent "
    "released_days quoted_lost_cents short_notice unknown_notice",
)
