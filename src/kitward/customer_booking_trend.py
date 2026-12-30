"""Customer booking trend: who is booking more, and do the bookings stick?

Demand trend follows the fleet held and revenue trend the money billed;
this follows booking itself. Reservations cohort by the UTC month they
were **created** in, inside the half-open window, so a January booking
for a March hire is January activity. Each cohort month shows bookings,
quoted/deposit cents, fleet asked for, lead time, and -- from current
status, no status history being kept -- converted (``confirmed`` or
``fulfilled``), still ``draft``, or lost (``cancelled``/``expired``).
Trend reads the booking **rate** per thirty days of exposure, never raw
counts; direction, halves, momentum and volatility reuse the demand
trend's exact rate machinery (scale-invariant). ``strong_growth`` is a
slope of five percent of the mean rate per month, ``growing`` one
percent, declines mirrored, ``insufficient_data`` under three months,
``no_bookings`` when nothing was placed; change against a zero rate is
``None``. Quoted money has its own normalised slope. Every customer
appears zero-filled, blocked flagged; ``customer_code`` lists only that
customer at fleet rank; ``depot_code``/``category_code`` narrow to
bookings holding a line on an asset currently homed there or in that
category, counted once at whole quoted/deposit while line/asset counts
cover in-scope lines only; line-less bookings count unfiltered and fall
out under either scope. Totals carry top customer, share and Herfindahl
concentration. Ten-year cap; ``limit`` caps the list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import DIRECTIONS as _DEMAND_DIRECTIONS
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
    _rounded,
)
from kitward.customer_booking_trend_cohort import STATUSES
from kitward.customer_booking_trend_cohort import blank as _blank
from kitward.customer_booking_trend_cohort import cohort as _cohort
from kitward.customer_booking_trend_reading import THIRTY_DAYS as _THIRTY_DAYS
from kitward.customer_booking_trend_reading import figures as _figures
from kitward.customer_booking_trend_reading import reasons as _reasons
from kitward.customer_booking_trend_reading import sum_buckets as _sum_buckets
from kitward.customer_booking_trend_reading import trend as _trend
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
DIRECTIONS = tuple(
    "no_bookings" if direction == "no_demand" else direction for direction in _DEMAND_DIRECTIONS
)

__all__ = [
    "DIRECTIONS",
    "STATUSES",
    "Instant",
    "customer_booking_trend",
    "customer_booking_trend_report",
    "customer_booking_trend_rows",
]


def customer_booking_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Booking trend per customer; read-only, ranked bookings/quoted/code.

    Every customer zero-filled; a customer filter keeps its fleet rank.
    """
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    wanted, depot, category = _customer_scope_filters(
        store, customer_code, depot_code, category_code
    )
    cap = _checked_limit(limit)
    by_customer, fleet = _cohort(store, starts, ends, month_index, depot, category)
    fleet_counts = [int(bucket["bookings"]) for bucket in fleet]
    fleet_quoted = [int(bucket["quoted_cents"]) for bucket in fleet]
    fleet_total, fleet_quoted_total = sum(fleet_counts), sum(fleet_quoted)
    customers = [
        (str(row["code"]), bool(row["blocked"]))
        for row in store.fetch_all("SELECT code, blocked FROM customers ORDER BY code")
    ]
    entries: list[dict[str, Any]] = []
    for code, blocked in customers:
        buckets = by_customer.get(code, [_blank() for _ in segments])
        counts = [int(bucket["bookings"]) for bucket in buckets]
        quoted = [int(bucket["quoted_cents"]) for bucket in buckets]
        total_bucket = _sum_buckets(buckets)
        entry: dict[str, Any] = dict(
            customer_code=code,
            blocked=blocked,
            months_touched=len(segments),
            share_percent=_percent(sum(counts), fleet_total),
            quoted_share_percent=_percent(sum(quoted), fleet_quoted_total),
            last_booking_at=(
                format_instant(total_bucket["last_created"])
                if total_bucket["last_created"] is not None
                else None
            ),
        )
        entry.update(_figures(total_bucket))
        entry.update(_trend(counts, quoted, exposure, fleet_counts, labels, buckets))
        entry["months"] = [
            dict(
                label=labels[pos],
                rate_bookings_per_30_days=_rounded(
                    Fraction(counts[pos] * _THIRTY_DAYS, exposure[pos]), "0.0001"
                ),
                share_percent=_percent(counts[pos], fleet_counts[pos]),
                **_figures(buckets[pos]),
            )
            for pos in range(len(segments))
        ]
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries = _rank_entries(
        entries,
        lambda e: (-int(e["bookings"]), -int(e["quoted_cents"]), str(e["customer_code"])),
    )
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: len(segments) >= 3,
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    fleet_trend = _trend(fleet_counts, fleet_quoted, exposure, fleet_counts, labels, fleet)
    top = entries[0] if entries and int(entries[0]["bookings"]) > 0 else None
    concentration = (
        _rounded(
            sum(
                (Fraction(int(e["bookings"]) * 100, fleet_total) ** 2 for e in entries), Fraction(0)
            )
        )
        if fleet_total > 0
        else None
    )
    listed, _truncated = _select_entries(
        entries, code_key="customer_code", wanted=wanted, limit=cap
    )
    totals: dict[str, Any] = dict(
        months_touched=len(segments),
        customers=len(customers),
        customers_with_bookings=sum(1 for e in entries if int(e["bookings"]) > 0),
        blocked_customers_with_bookings=sum(
            1 for e in entries if e["blocked"] and int(e["bookings"]) > 0
        ),
        fleet_direction=fleet_trend["direction"],
        fleet_slope_bookings_per_month=fleet_trend["slope_bookings_per_month"],
        direction_counts=direction_counts,
        fastest_growing_customer=str(fastest["customer_code"]) if fastest else None,
        steepest_declining_customer=str(steepest["customer_code"]) if steepest else None,
        top_customer=str(top["customer_code"]) if top else None,
        top_customer_share_percent=top["share_percent"] if top else None,
        booking_concentration_hhi=concentration,
    )
    totals.update(_figures(_sum_buckets(fleet)))
    months = [
        dict(
            **_month_head(year, month, labels, exposure, pos),
            rate_bookings_per_30_days=_rounded(
                Fraction(fleet_counts[pos] * _THIRTY_DAYS, exposure[pos]), "0.0001"
            ),
            active_customers=sum(
                1 for series in by_customer.values() if int(series[pos]["bookings"]) > 0
            ),
            **_figures(fleet[pos]),
        )
        for pos, (year, month, _) in enumerate(segments)
    ]
    return dict(
        starts_at=format_instant(starts),
        ends_at=format_instant(ends),
        customer_code=wanted,
        depot_code=depot,
        category_code=category,
        months=months,
        customers=listed,
        totals=totals,
    )


customer_booking_trend = _rate_single_fn(
    customer_booking_trend_report,
    {"fleet_bookings": "bookings"},
    head=("depot_code", "category_code"),
    raw=True,
)


customer_booking_trend_rows = _scoped_rows_fn(
    "customer", "report is not a customer booking trend report"
)
