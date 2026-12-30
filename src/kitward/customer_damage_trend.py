"""Customer damage trend: whose hires keep coming back damaged?

The damage report ranks one window; this follows each customer's
damage *rate* month by month. Cohort: rentals **returned** in the
half-open window, in their return UTC month whenever the damage
was recorded, so incidence reads against the returns that could
have caused it. A rental is damaged when its ledger holds a
positive damage charge; credits (settlements, waivers) never
un-damage it and are shown beside gross, net being gross less
credits. Claims on cohort rentals are counted beside the charges,
never summed with them: the same damage can sit in both views.
Severity bands judge each damaged rental's gross amount. Partial
months ``complete: False``, never scaled; a month with no returns
has a ``None`` rate and leaves the slope. Trend is the exact
least-squares slope in percentage points over returned months:
``strong_worsening`` at five a month, ``worsening`` at one,
improvement mirrored, ``insufficient_data`` under three returned
months, ``no_damage``/``no_returns`` when quiet. Halves and
momentum pool damaged over returns. Depot/category narrow by the
rental's first line (depot code, then asset code, current register
values); line-less rentals count unfiltered and are reported as
unattributed. Every customer zero-filled, blocked flagged;
``limit`` caps the list only; window capped at ten years.
Read-only."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
    _rounded,
)
from kitward.customer_damage_trend_cohort import cohort as _cohort
from kitward.customer_damage_trend_entry import blank_series as _blank_series
from kitward.customer_damage_trend_entry import customer_entries as _customer_entries
from kitward.customer_damage_trend_entry import damage_trend as _damage_trend
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import customer_scope_filters as _customer_scope_filters
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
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
    "customer_damage_trend",
    "customer_damage_trend_report",
    "customer_damage_trend_rows",
]

DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improving",
    "insufficient_data",
    "no_damage",
    "no_returns",
)


def customer_damage_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Damage-rate trend per customer; ranked by damaged rentals,
    then exact rate, then net damage cents, then code."""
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

    by_customer: dict[str, dict[str, list[int]]] = {}
    gross_by_customer: dict[str, list[int]] = {}
    settled_by_customer: dict[str, int] = {}
    for rental in entries:
        returned = rental["returned_at"]
        pos = month_index[(returned.year, returned.month)]
        code = str(rental["customer_code"])
        series = by_customer.setdefault(code, _blank_series(count))
        series["returns"][pos] += 1
        series["gross"][pos] += int(rental["gross_cents"])
        series["credits"][pos] += int(rental["credits_cents"])
        series["claims"][pos] += int(rental["claims"])
        series["claimed"][pos] += int(rental["claimed_cents"])
        series["assessed"][pos] += int(rental["assessed_cents"])
        series["recovery"][pos] += int(rental["recovery_cents"])
        settled_by_customer[code] = settled_by_customer.get(code, 0) + int(rental["settled_claims"])
        if rental["damaged"]:
            series["damaged"][pos] += 1
            gross_by_customer.setdefault(code, []).append(int(rental["gross_cents"]))
    fleet_returns, fleet_damaged = fleet_series("returns"), fleet_series("damaged")
    fleet_total_damaged = sum(fleet_damaged)
    rows = store.fetch_all("SELECT code, blocked FROM customers ORDER BY code")
    customers = [(str(row["code"]), bool(row["blocked"])) for row in rows]
    ranked = _customer_entries(
        customers,
        by_customer,
        gross_by_customer,
        settled_by_customer,
        fleet_damaged,
        fleet_total_damaged,
        labels,
        count,
    )
    worsening, improving = _finish_exact(
        ranked, slope_key="_exact_slope", drop_keys=("_exact_share_shift",)
    )
    direction_counts = _direction_counts(ranked, DIRECTIONS)
    fleet_trend = _damage_trend(fleet_returns, fleet_damaged, fleet_damaged, labels)
    top = ranked[0] if ranked and int(ranked[0]["damaged"]) > 0 else None
    concentration = None
    if fleet_total_damaged > 0:
        squares = (Fraction(int(e["damaged"]) * 100, fleet_total_damaged) ** 2 for e in ranked)
        concentration = _rounded(sum(squares, Fraction(0)))
    listed, _truncated = _select_entries(ranked, code_key="customer_code", wanted=wanted, limit=cap)
    totals = dict(
        returns=sum(fleet_returns),
        damaged=fleet_total_damaged,
        undamaged=sum(fleet_returns) - fleet_total_damaged,
        damage_rate_percent=_percent(fleet_total_damaged, sum(fleet_returns)),
        damage_gross_cents=fleet_total("gross"),
        damage_credits_cents=fleet_total("credits"),
        damage_net_cents=fleet_total("gross") - fleet_total("credits"),
        claims=fleet_total("claims"),
        claimed_cents=fleet_total("claimed"),
        assessed_cents=fleet_total("assessed"),
        settled_claims=sum(settled_by_customer.values()),
        recovery_cents=fleet_total("recovery"),
        unattributed_returns=sum(1 for e in entries if e["depot_code"] is None),
        months_touched=count,
        complete_months=sum(_complete_flags(segments)),
        customers=len(customers),
        customers_with_returns=sum(1 for e in ranked if int(e["returns"]) > 0),
        customers_with_damage=sum(1 for e in ranked if int(e["damaged"]) > 0),
        blocked_customers_with_damage=sum(
            1 for e in ranked if e["blocked"] and int(e["damaged"]) > 0
        ),
        repeat_damage_customers=sum(1 for e in ranked if int(e["damaged"]) >= 3),
        fleet_direction=fleet_trend["direction"],
        fleet_slope_points_per_month=fleet_trend["slope_points_per_month"],
        direction_counts=direction_counts,
        fastest_worsening_customer=str(worsening["customer_code"]) if worsening else None,
        most_improving_customer=str(improving["customer_code"]) if improving else None,
        top_damage_customer=str(top["customer_code"]) if top else None,
        top_damage_share_percent=top["share_percent"] if top else None,
        damage_concentration_hhi=concentration,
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
                damaged=fleet_damaged[pos],
                damage_rate_percent=_percent(fleet_damaged[pos], fleet_returns[pos]),
                damage_gross_cents=fleet_series("gross")[pos],
                damage_credits_cents=fleet_series("credits")[pos],
                damage_net_cents=fleet_series("gross")[pos] - fleet_series("credits")[pos],
                claims=fleet_series("claims")[pos],
                active_customers=sum(1 for s in by_customer.values() if s["returns"][pos] > 0),
                damaging_customers=sum(1 for s in by_customer.values() if s["damaged"][pos] > 0),
            )
            for pos, (year, month, seconds) in enumerate(segments)
        ],
        customers=listed,
        totals=totals,
    )


customer_damage_trend = _rate_single_fn(
    customer_damage_trend_report,
    {"fleet_damaged": "damaged"},
    head=("depot_code", "category_code"),
    raw=True,
)


customer_damage_trend_rows = _scoped_rows_fn(
    "customer",
    "report is not a customer damage trend",
    (
        "label",
        "returns",
        "damaged",
        "undamaged",
        "damage_rate_percent",
        "share_percent",
        "damage_gross_cents",
        "damage_credits_cents",
        "damage_net_cents",
        "claims",
        "claimed_cents",
    ),
)
