"""Customer cancellation trend: whose bookings keep falling through?

The cancellation report ranks one window; this follows each
customer's cancellation *rate* month by month. Cohort: reservations
**created** in the half-open window, in their creation UTC month
whatever their status (a March booking cancelled in April counts
against March). Partial months ``complete: False``, never scaled; a
month with no bookings has a ``None`` rate and leaves the slope.
Trend is the exact least-squares slope in percentage points over
booked months: ``strong_worsening`` at five a month, ``worsening``
at one, improvement mirrored, ``insufficient_data`` under three
booked months, ``no_cancellations``/``no_bookings`` when quiet.
Halves/momentum pool cancellations over bookings. Notice is the
earliest cancelled audit row; missing is ``unknown_notice``.
Depot/category narrow by first line, as the cancellation report.
Every customer zero-filled, blocked flagged; ``limit`` caps the
list only; window capped at ten years. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.booking_cancellation import _cohort
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
    _rounded,
)
from kitward.customer_cancellation_trend_entry import accumulate as _accumulate
from kitward.customer_cancellation_trend_entry import blank as _blank
from kitward.customer_cancellation_trend_entry import customer_entry as _customer_entry
from kitward.customer_cancellation_trend_entry import rank_key as _rank_key
from kitward.customer_cancellation_trend_reading import DIRECTIONS
from kitward.customer_cancellation_trend_reading import trend as _trend
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import customer_scope_filters as _customer_scope_filters
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant

Instant = datetime | str

__all__ = [
    "DIRECTIONS",
    "Instant",
    "customer_cancellation_trend",
    "customer_cancellation_trend_report",
    "customer_cancellation_trend_rows",
]


def customer_cancellation_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Cancellation-rate trend per customer; ranked by cancellations,
    then exact rate, then cancelled quoted value, then code."""
    starts, ends, segments, month_index, _exposure, labels = _rate_window(starts_at, ends_at)
    wanted, depot, category = _customer_scope_filters(
        store, customer_code, depot_code, category_code
    )
    cap = _checked_limit(limit)
    count = len(segments)
    entries = _cohort(store, starts, ends)
    if depot is not None:
        entries = [entry for entry in entries if entry["depot_code"] == depot]
    if category is not None:
        entries = [entry for entry in entries if entry["category_code"] == category]

    def fleet_series(key: str) -> list[int]:
        return [sum(s[key][pos] for s in by_customer.values()) for pos in range(count)]

    def fleet_total(key: str) -> int:
        return sum(sum(s[key]) for s in by_customer.values())

    by_customer = _accumulate(entries, month_index, count)
    fleet_bookings, fleet_cancelled = fleet_series("bookings"), fleet_series("cancelled")
    fleet_total_cancelled = sum(fleet_cancelled)
    rows = store.fetch_all("SELECT code, blocked FROM customers ORDER BY code")
    customers = [(str(row["code"]), bool(row["blocked"])) for row in rows]
    ranked = [
        _customer_entry(
            code,
            blocked,
            by_customer.get(code, _blank(count)),
            fleet_cancelled,
            labels,
            fleet_total_cancelled,
        )
        for code, blocked in customers
    ]
    ranked = _rank_entries(ranked, _rank_key)
    worsening, improving = _finish_exact(
        ranked, slope_key="_exact_slope", drop_keys=("_exact_share_shift",)
    )
    direction_counts = _direction_counts(ranked, DIRECTIONS)
    fleet_trend = _trend(fleet_bookings, fleet_cancelled, fleet_cancelled, labels)
    top = ranked[0] if ranked and int(ranked[0]["cancelled"]) > 0 else None
    concentration = None
    if fleet_total_cancelled > 0:
        squares = (Fraction(int(e["cancelled"]) * 100, fleet_total_cancelled) ** 2 for e in ranked)
        concentration = _rounded(sum(squares, Fraction(0)))
    listed, _truncated = _select_entries(ranked, code_key="customer_code", wanted=wanted, limit=cap)
    totals = dict(
        bookings=sum(fleet_bookings),
        cancelled=fleet_total_cancelled,
        cancellation_rate_percent=_percent(fleet_total_cancelled, sum(fleet_bookings)),
        quoted_cents=fleet_total("quoted"),
        cancelled_quoted_cents=fleet_total("cancelled_quoted"),
        released_asset_seconds=fleet_total("released"),
        short_notice_count=fleet_total("short_notice"),
        unknown_notice_count=fleet_total("unknown_notice"),
        months_touched=count,
        complete_months=sum(_complete_flags(segments)),
        customers=len(customers),
        customers_with_bookings=sum(1 for e in ranked if int(e["bookings"]) > 0),
        customers_with_cancellations=sum(1 for e in ranked if int(e["cancelled"]) > 0),
        blocked_customers_with_cancellations=sum(
            1 for e in ranked if e["blocked"] and int(e["cancelled"]) > 0
        ),
        repeat_cancellers=sum(1 for e in ranked if int(e["cancelled"]) >= 3),
        fleet_direction=fleet_trend["direction"],
        fleet_slope_points_per_month=fleet_trend["slope_points_per_month"],
        direction_counts=direction_counts,
        fastest_worsening_customer=str(worsening["customer_code"]) if worsening else None,
        most_improving_customer=str(improving["customer_code"]) if improving else None,
        top_canceller=str(top["customer_code"]) if top else None,
        top_canceller_share_percent=top["share_percent"] if top else None,
        cancellation_concentration_hhi=concentration,
    )
    return dict(
        starts_at=format_instant(starts),
        ends_at=format_instant(ends),
        customer_code=wanted,
        depot_code=depot,
        category_code=category,
        months=[
            dict(
                **_month_head(year, month, labels, _exposure, pos, with_exposure=False),
                bookings=fleet_bookings[pos],
                cancelled=fleet_cancelled[pos],
                cancellation_rate_percent=_percent(fleet_cancelled[pos], fleet_bookings[pos]),
                quoted_cents=fleet_series("quoted")[pos],
                cancelled_quoted_cents=fleet_series("cancelled_quoted")[pos],
                released_asset_seconds=fleet_series("released")[pos],
                active_customers=sum(1 for s in by_customer.values() if s["bookings"][pos] > 0),
                cancelling_customers=sum(
                    1 for s in by_customer.values() if s["cancelled"][pos] > 0
                ),
            )
            for pos, (year, month, seconds) in enumerate(segments)
        ],
        customers=listed,
        totals=totals,
    )


customer_cancellation_trend = _rate_single_fn(
    customer_cancellation_trend_report,
    {"fleet_cancelled": "cancelled"},
    head=("depot_code", "category_code"),
    raw=True,
)


customer_cancellation_trend_rows = _scoped_rows_fn(
    "customer",
    "report is not a customer cancellation trend",
    (
        "label",
        "bookings",
        "cancelled",
        "kept",
        "cancellation_rate_percent",
        "share_percent",
        "quoted_cents",
        "cancelled_quoted_cents",
        "released_asset_seconds",
        "short_notice_count",
        "unknown_notice_count",
    ),
)
