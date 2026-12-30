"""Customer demand trend: whose appetite for the fleet is rising or fading?

Customer revenue trend follows the money a customer was billed; this report
follows the fleet they actually held. Over a window of calendar months it
answers, per customer, whether demand is trending up, holding, or falling
away, how fast, and whether they are gaining or losing fleet share while
they do so -- so a customer quietly doubling their hire inside a flat
fleet, or one drifting away while the fleet grows, is visible by name
before the revenue line moves. Demand is gross clipped asset-seconds of
``confirmed`` and ``fulfilled`` reservation lines overlapping the half-open
window, the same demand the category demand trend measures: drafts,
cancellations and expiries never held an asset, endpoint touches
contribute nothing, and two lines on one asset both count. Each second is
attributed to the UTC month it falls in, splitting lines at month
boundaries, so customer months sum to the fleet month and window total
exactly. Distinct reservations, assets and lines touching a
customer-month sit beside the seconds; a hire crossing a month boundary
counts in each month it touches, and once in the window totals. Quoted
money never appears: a discounted hire and a full-price hire of the same
length demand the same fleet.

Trend is read on the monthly **rate** -- demand over exposure seconds that
month, asset-days demanded per day -- never raw monthly seconds, so
February and partial edge months are not punished for being short. The
slope, direction bands, halves, momentum and volatility are the category
demand trend's exact machinery, shared rather than copied:
``strong_growth`` at a slope of at least five percent of the
exposure-weighted mean rate per month, ``growing`` at one percent,
declines mirrored, ``stable`` between, ``insufficient_data`` under three
touched months, ``no_demand`` for a customer who demanded nothing. A
change against a zero earlier rate is ``None``, never an invented
infinity. Peak and trough read the rate, ties earliest.

Every registered customer appears zero-filled, blocked customers flagged
rather than hidden -- demand recorded before a block, or seeded directly,
is still demand the fleet carried. ``customer_code`` lists only that
customer at its fleet rank; ``depot_code`` and ``category_code`` narrow
the demand itself to lines on assets currently homed at that depot or in
that category (current register values, the documented limit), so shares
then read against the narrowed fleet. Totals carry the top customer, its
share and a Herfindahl index of demand concentration, so dependence on
one customer's appetite is stated beside the trend. The window is capped
at ten years; ``limit`` caps the ranked customer list only, totals and
fleet months always cover everyone in scope. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import (
    DIRECTIONS,
    _checked_limit,
    _rounded,
    _trend,
)
from kitward.customer_demand_trend_cohort import demand as _demand
from kitward.customer_demand_trend_entry import customer_entries as _customer_entries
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
    "Instant",
    "_scope_filter",
    "customer_demand_trend",
    "customer_demand_trend_report",
    "customer_demand_trend_rows",
]


def customer_demand_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Demand trend per customer over a window of calendar months.

    Read-only; every customer zero-filled, ranked by demand then code.
    A customer filter lists only that customer, keeping its fleet rank.
    """
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    wanted, depot, category = _customer_scope_filters(
        store, customer_code, depot_code, category_code
    )
    cap = _checked_limit(limit)
    seconds_by_customer, reservations_by, assets_by, lines_by, fleet_seen = _demand(
        store, starts, ends, month_index, depot, category
    )
    fleet_demand = [
        sum(series[pos] for series in seconds_by_customer.values()) for pos in range(len(segments))
    ]
    fleet_total = sum(fleet_demand)
    customers = [
        (str(row["code"]), bool(row["blocked"]))
        for row in store.fetch_all("SELECT code, blocked FROM customers ORDER BY code")
    ]
    entries = _customer_entries(
        customers,
        seconds_by_customer,
        reservations_by,
        assets_by,
        lines_by,
        month_count=len(segments),
        labels=labels,
        exposure=exposure,
        fleet_demand=fleet_demand,
        fleet_total=fleet_total,
    )
    entries = _rank_entries(
        entries, lambda entry: (-int(entry["demand_seconds"]), str(entry["customer_code"]))
    )
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: len(segments) >= 3,
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    fleet_trend = _trend(fleet_demand, exposure, fleet_demand, labels)
    top = entries[0] if entries and int(entries[0]["demand_seconds"]) > 0 else None
    concentration = (
        _rounded(
            sum(
                (
                    Fraction(int(entry["demand_seconds"]) * 100, fleet_total) ** 2
                    for entry in entries
                ),
                Fraction(0),
            )
        )
        if fleet_total > 0
        else None
    )
    listed, _truncated = _select_entries(
        entries, code_key="customer_code", wanted=wanted, limit=cap
    )
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "customer_code": wanted,
        "depot_code": depot,
        "category_code": category,
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos),
                "demand_seconds": fleet_demand[pos],
                "demand_asset_days": _rounded(Fraction(fleet_demand[pos], 86400), "0.0001"),
                "rate": _rounded(Fraction(fleet_demand[pos], exposure[pos]), "0.0001"),
                "reservations": len(fleet_seen[pos]),
                "active_customers": sum(
                    1 for series in seconds_by_customer.values() if series[pos] > 0
                ),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "customers": listed,
        "totals": {
            "demand_seconds": fleet_total,
            "demand_asset_days": _rounded(Fraction(fleet_total, 86400), "0.0001"),
            "months_touched": len(segments),
            "complete_months": sum(_complete_flags(segments)),
            "customers": len(customers),
            "customers_with_demand": sum(1 for e in entries if int(e["demand_seconds"]) > 0),
            "blocked_customers_with_demand": sum(
                1 for e in entries if e["blocked"] and int(e["demand_seconds"]) > 0
            ),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_rate_per_month": fleet_trend["slope_rate_per_month"],
            "fleet_slope_percent_of_mean": fleet_trend["slope_percent_of_mean"],
            "direction_counts": direction_counts,
            "fastest_growing_customer": str(fastest["customer_code"]) if fastest else None,
            "steepest_declining_customer": str(steepest["customer_code"]) if steepest else None,
            "top_customer": str(top["customer_code"]) if top else None,
            "top_customer_share_percent": top["share_percent"] if top else None,
            "demand_concentration_hhi": concentration,
        },
    }


customer_demand_trend = _rate_single_fn(
    customer_demand_trend_report,
    {"fleet_demand_seconds": "demand_seconds"},
    head=("depot_code", "category_code"),
    raw=True,
)


customer_demand_trend_rows = _scoped_rows_fn(
    "customer",
    "report is not a customer demand trend report",
    (
        "label",
        "demand_seconds",
        "demand_asset_days",
        "rate",
        "share_percent",
        "reservations",
        "assets",
        "reservation_lines",
    ),
)
