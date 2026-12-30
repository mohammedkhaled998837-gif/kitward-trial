"""Asset maintenance trend: is each machine costing more to keep?

Maintenance cost reports read one window in aggregate. This joins
the workshop ledger per machine over calendar months: orders are
counted in the UTC month they start, done cost is the money of
orders starting that month whose status is ``done`` as the ledger
stands now, and scheduled or in-progress cost starting that month
is committed money beside it, never added to done cost. Cancelled
orders count beside both and carry no cost into either figure.
Downtime is separate from order counting: the merged seconds of
``done`` and ``in_progress`` orders clipped to the window and to
each month, so overlapping orders on one machine count once and a
long order splits across the months it actually occupies; it is
reported beside exposure as a percent, never scaled for partial
months. Open exposure at the window end -- scheduled or
in-progress orders created before the end, the overdue subset
whose planned end has passed, and their committed cost -- sits
beside the trend, not in it. Trend reads monthly done cost: an
exact least-squares slope in cents per month and as a percent of
mean monthly done cost, ``strong_rising`` at five percent of the
mean a month, ``rising`` at one, falls mirrored, ``stable``
between, under two months with done orders ``insufficient_data``,
no done orders ``no_maintenance``. Halves and momentum compare
done cost, change off a zero base is ``None``, never invented.
Every asset appears zero-filled, retired and lost included;
depot/category are current register values and the filters narrow
the fleet itself. Ten-year cap; ``limit`` caps the ranked list
only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_maintenance_trend_cohort import blank_month as _blank_month
from kitward.asset_maintenance_trend_cohort import open_orders as _open_orders
from kitward.asset_maintenance_trend_cohort import orders as _orders
from kitward.asset_maintenance_trend_reading import DIRECTIONS
from kitward.asset_maintenance_trend_reading import EXPENSIVE_CENTS as _EXPENSIVE_CENTS
from kitward.asset_maintenance_trend_reading import reasons as _reasons
from kitward.asset_maintenance_trend_reading import trend as _trend
from kitward.category_demand_trend import (
    _moment,
    _month_segments,
    _percent,
)
from kitward.store import Store
from kitward.timeparse import require_window
from kitward.trend_support import complete_month_count as _complete_months
from kitward.trend_support import direction_counts as _direction_counts
from kitward.trend_support import drop_exact as _drop_exact
from kitward.trend_support import finish_rate_report as _finish
from kitward.trend_support import month_ints as _month_ints
from kitward.trend_support import month_max as _month_max
from kitward.trend_support import month_sums as _month_sums
from kitward.trend_support import per_count as _per_count
from kitward.trend_support import rate_asset_single_fn as _single_fn
from kitward.trend_support import rate_entries as _rate_entries
from kitward.trend_support import rate_flat_rows_fn as _flat_rows_fn
from kitward.trend_support import rate_month_head as _month_head
from kitward.trend_support import rate_scaffold_fn as _scaffold_fn
from kitward.trend_support import seconds_days as _seconds_days
from kitward.trend_support import slope_extreme as _slope_extreme

Instant = datetime | str

__all__ = [
    "DIRECTIONS",
    "Instant",
    "asset_maintenance_trend",
    "asset_maintenance_trend_report",
    "asset_maintenance_trend_rows",
]


_scaffold = _scaffold_fn(
    lambda store, s: _orders(store, s.starts, s.ends, s.segments),
    _blank_month,
    _trend,
    moment_fn=_moment,
    require_window_fn=require_window,
    month_segments_fn=_month_segments,
    extra_fn=lambda store, s: _open_orders(store, s.ends),
    max_key="max_cost_cents",
    set_keys=(),
    counter_keys=("kinds",),
    skip_keys=("intervals",),
)


def asset_maintenance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Maintenance trend per asset; read-only, zero-filled, ranked by cost."""
    scope, assets, cohort, fleet_months, fleet_trend, open_orders = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit
    )
    segments, exposure, labels = scope.segments, scope.exposure, scope.labels
    fleet_cost = int(fleet_trend["done_cost_cents"])
    total_exposure = sum(exposure)

    def build(asset: dict[str, Any], code: str, months: list[dict[str, Any]]) -> dict[str, Any]:
        for month in months:
            month.pop("intervals", None)
        trend = _trend(months, labels)
        done = int(trend["done"])
        cost = int(trend["done_cost_cents"])
        downtime = _total(months, "downtime_seconds")
        kinds: dict[str, int] = {}
        for month in months:
            for kind, count in month["kinds"].items():
                kinds[kind] = kinds.get(kind, 0) + count
        entry: dict[str, Any] = {**asset, "months_touched": len(segments)}
        entry.update(
            orders=_total(months, "orders"),
            scheduled=_total(months, "scheduled"),
            in_progress=_total(months, "in_progress"),
            cancelled=_total(months, "cancelled"),
            committed_cost_cents=_total(months, "committed_cost_cents"),
            max_cost_cents=_month_max(months, "max_cost_cents"),
            average_cost_per_done_cents=_per_count(cost, done),
            share_of_done_cost_percent=_percent(cost, fleet_cost),
            downtime_seconds=downtime,
            downtime_days=_seconds_days(downtime, "0.01"),
            downtime_percent=_percent(downtime, total_exposure),
            kinds=dict(sorted(kinds.items())),
            **open_orders.get(
                code, {"open_orders": 0, "open_overdue": 0, "open_committed_cents": 0}
            ),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(
                    months[pos],
                    "orders scheduled in_progress done cancelled done_cost_cents "
                    "committed_cost_cents max_cost_cents downtime_seconds",
                ),
                "downtime_percent": _percent(int(months[pos]["downtime_seconds"]), exposure[pos]),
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
        lambda entry: (-int(entry["done_cost_cents"]), -int(entry["done"]), entry["asset_code"]),
    )
    fastest = _slope_extreme(entries, "_exact_slope_percent")
    direction_counts = _direction_counts(entries, DIRECTIONS)
    _drop_exact(entries, "_exact_slope_percent")
    months = [
        {
            **_month_head(scope, pos),
            **_month_ints(
                fleet_months[pos],
                "orders done done_cost_cents committed_cost_cents downtime_seconds",
            ),
        }
        for pos in range(len(segments))
    ]
    return _finish(
        scope,
        months,
        entries,
        {
            **_month_sums(entries, ("orders", "scheduled", "in_progress")),
            "done": fleet_trend["done"],
            "cancelled": _total(entries, "cancelled"),
            "done_cost_cents": fleet_cost,
            **_month_sums(
                entries,
                (
                    "committed_cost_cents",
                    "downtime_seconds",
                    "open_orders",
                    "open_overdue",
                    "open_committed_cents",
                ),
            ),
            "months_touched": len(segments),
            "complete_months": _complete_months(scope),
            "assets": len(assets),
            "assets_with_done": sum(1 for e in entries if int(e["done"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_cents_per_month": fleet_trend["slope_cents_per_month"],
            "fleet_slope_percent_of_mean": fleet_trend["slope_percent_of_mean"],
            "direction_counts": direction_counts,
            "fastest_rising_asset": str(fastest["asset_code"]) if fastest else None,
        },
        expensive_cost_cents=_EXPENSIVE_CENTS,
    )


asset_maintenance_trend = _single_fn(
    asset_maintenance_trend_report, "fleet_done_cost_cents", "done_cost_cents"
)


asset_maintenance_trend_rows = _flat_rows_fn(
    "maintenance",
    "orders scheduled in_progress done cancelled done_cost_cents "
    "committed_cost_cents max_cost_cents downtime_seconds downtime_percent",
    customers=False,
)
