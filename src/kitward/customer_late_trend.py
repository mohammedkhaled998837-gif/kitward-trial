"""Customer late trend: whose returns keep slipping later?

The late-return report ranks one window; this follows each
customer's late *rate* month by month. Cohort: rentals **returned**
in the half-open window, in their return UTC month whenever they
were due. Partial months ``complete: False``, never scaled; a
month with no returns has a ``None`` rate and leaves the slope.
Late means at least one billable day past due plus the two-hour
grace, exactly as the return path computes it; returns inside
grace are ``within_grace``, never late. Trend is the exact
least-squares slope in percentage points over returned months:
``strong_worsening`` at five a month, ``worsening`` at one,
improvement mirrored, ``insufficient_data`` under three returned
months, ``no_late_returns``/``no_returns`` when quiet.
Halves/momentum pool late over returns. Money is exact cents:
charged is what the ledger holds, expected is billable days times
snapshotted rates, variance is charged less expected (negative
when fees were waived). Depot/category narrow by first line.
Every customer zero-filled, blocked flagged; ``limit`` caps the
list only; window capped at ten years. Read-only."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
    _rounded,
)
from kitward.customer_late_trend_entry import accumulate as _accumulate
from kitward.customer_late_trend_entry import blank as _blank
from kitward.customer_late_trend_entry import customer_entry as _customer_entry
from kitward.customer_late_trend_entry import rank_key as _rank_key
from kitward.customer_late_trend_reading import DIRECTIONS
from kitward.customer_late_trend_reading import reasons as _reasons
from kitward.customer_late_trend_reading import trend as _trend
from kitward.late_return_analytics_data import _cohort
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import customer_scope_filters as _customer_scope_filters
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_code_filter as _scope_filter
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant

Instant = datetime | str

__all__ = [
    "DIRECTIONS",
    "Instant",
    "_reasons",
    "_scope_filter",
    "_trend",
    "customer_late_trend",
    "customer_late_trend_report",
    "customer_late_trend_rows",
]


def customer_late_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Late-rate trend per customer; ranked by late returns, then
    exact rate, then billable late days, then code."""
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

    by_customer, late_seconds_by_customer, max_late_days = _accumulate(entries, month_index, count)

    def fleet_series(key: str) -> list[int]:
        return [sum(s[key][pos] for s in by_customer.values()) for pos in range(count)]

    def fleet_total(key: str) -> int:
        return sum(sum(s[key]) for s in by_customer.values())

    fleet_returns, fleet_late = fleet_series("returns"), fleet_series("late")
    fleet_total_late = sum(fleet_late)
    rows = store.fetch_all("SELECT code, blocked FROM customers ORDER BY code")
    customers = [(str(row["code"]), bool(row["blocked"])) for row in rows]
    ranked = [
        _customer_entry(
            code,
            blocked,
            by_customer.get(code, _blank(count)),
            fleet_late=fleet_late,
            fleet_total_late=fleet_total_late,
            labels=labels,
            late_seconds=sorted(late_seconds_by_customer.get(code, [])),
            max_late_days=max_late_days.get(code),
        )
        for code, blocked in customers
    ]
    ranked = _rank_entries(ranked, _rank_key)
    worsening, improving = _finish_exact(
        ranked, slope_key="_exact_slope", drop_keys=("_exact_share_shift",)
    )
    direction_counts = _direction_counts(ranked, DIRECTIONS)
    fleet_trend = _trend(fleet_returns, fleet_late, fleet_late, labels)
    top = ranked[0] if ranked and int(ranked[0]["late"]) > 0 else None
    concentration = None
    if fleet_total_late > 0:
        squares = (Fraction(int(e["late"]) * 100, fleet_total_late) ** 2 for e in ranked)
        concentration = _rounded(sum(squares, Fraction(0)))
    listed, _truncated = _select_entries(ranked, code_key="customer_code", wanted=wanted, limit=cap)
    totals = dict(
        returns=sum(fleet_returns),
        late=fleet_total_late,
        on_time=sum(fleet_returns) - fleet_total_late,
        late_rate_percent=_percent(fleet_total_late, sum(fleet_returns)),
        within_grace_count=fleet_total("within_grace"),
        early_count=fleet_total("early"),
        total_late_days=fleet_total("late_days"),
        total_late_seconds=fleet_total("late_seconds"),
        late_charged_cents=fleet_total("charged"),
        late_expected_cents=fleet_total("expected"),
        late_variance_cents=fleet_total("charged") - fleet_total("expected"),
        unattributed_returns=sum(1 for e in entries if e["depot_code"] is None),
        months_touched=count,
        complete_months=sum(_complete_flags(segments)),
        customers=len(customers),
        customers_with_returns=sum(1 for e in ranked if int(e["returns"]) > 0),
        customers_with_late=sum(1 for e in ranked if int(e["late"]) > 0),
        blocked_customers_with_late=sum(1 for e in ranked if e["blocked"] and int(e["late"]) > 0),
        repeat_late_customers=sum(1 for e in ranked if int(e["late"]) >= 3),
        fleet_direction=fleet_trend["direction"],
        fleet_slope_points_per_month=fleet_trend["slope_points_per_month"],
        direction_counts=direction_counts,
        fastest_worsening_customer=str(worsening["customer_code"]) if worsening else None,
        most_improving_customer=str(improving["customer_code"]) if improving else None,
        top_late_customer=str(top["customer_code"]) if top else None,
        top_late_share_percent=top["share_percent"] if top else None,
        late_concentration_hhi=concentration,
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
                returns=fleet_returns[pos],
                late=fleet_late[pos],
                late_rate_percent=_percent(fleet_late[pos], fleet_returns[pos]),
                total_late_days=fleet_series("late_days")[pos],
                late_charged_cents=fleet_series("charged")[pos],
                late_expected_cents=fleet_series("expected")[pos],
                active_customers=sum(1 for s in by_customer.values() if s["returns"][pos] > 0),
                late_customers=sum(1 for s in by_customer.values() if s["late"][pos] > 0),
            )
            for pos, (year, month, seconds) in enumerate(segments)
        ],
        customers=listed,
        totals=totals,
    )


customer_late_trend = _rate_single_fn(
    customer_late_trend_report,
    {"fleet_late": "late"},
    head=("depot_code", "category_code"),
    raw=True,
)


customer_late_trend_rows = _scoped_rows_fn(
    "customer",
    "report is not a customer late trend",
    (
        "label",
        "returns",
        "late",
        "on_time",
        "within_grace_count",
        "late_rate_percent",
        "share_percent",
        "total_late_days",
        "total_late_seconds",
        "late_charged_cents",
        "late_expected_cents",
    ),
)
