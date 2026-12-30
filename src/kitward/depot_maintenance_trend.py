"""Depot maintenance trend: is each depot's workshop bill rising?

Orders are counted in the UTC month their window starts, whenever
created or finished, at the asset's current home depot, so depot
months sum to the fleet exactly; ``category_code`` narrows to
assets currently in that category (current register values, the
documented limit). Money stays apart by outcome: done cost is
spent, open cost is booked, cancelled cost is shown beside them,
never netted away. Downtime is the booked window of every
non-cancelled order; completion is done over resolved (done plus
cancelled), so open orders neither pass nor fail yet. Orders still
open past their booked end at the window end are the chase list
beside the trend, whenever they started.

Trend reads monthly done cost zero-filled -- a silent month really
spent nothing -- with an exact least-squares slope judged against
mean monthly done cost: ``strong_worsening`` at five percent a
month, ``worsening`` at one, improvements mirrored, ``stable``
between, under two ordered months ``insufficient_data``, orders
without finished cost ``no_done_cost``, never ordered
``no_orders``. Every depot zero-filled, inactive included.
Ten-year cap; ``limit`` caps the ranked list only. Read-only.

Cohort loading and the trend reading live in
``depot_maintenance_trend_reading``; ``DIRECTIONS``, ``_blank``,
``_month_entry`` and ``_trend`` are re-exported here for the kit,
customer and category maintenance trends.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
    _rounded,
)
from kitward.depot_maintenance_trend_reading import DIRECTIONS
from kitward.depot_maintenance_trend_reading import blank as _blank
from kitward.depot_maintenance_trend_reading import cohort as _cohort
from kitward.depot_maintenance_trend_reading import month_entry as _month_entry
from kitward.depot_maintenance_trend_reading import open_overdue as _open_overdue
from kitward.depot_maintenance_trend_reading import reasons as _reasons
from kitward.depot_maintenance_trend_reading import trend as _trend
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import require_category_code as _require_category_code
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "DIRECTIONS",
    "Instant",
    "depot_maintenance_trend",
    "depot_maintenance_trend_report",
    "depot_maintenance_trend_rows",
]

Instant = datetime | str
_FLEET_KEYS = ("orders", "done", "cancelled", "done_cost_cents", "downtime_seconds")
_TOTAL_KEYS = (
    "scheduled",
    "in_progress",
    "done",
    "cancelled",
    "resolved",
    "open_orders",
    "open_cost_cents",
    "cancelled_cost_cents",
    "downtime_seconds",
    "open_overdue",
)


def depot_maintenance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Maintenance trend per depot; read-only, zero-filled, ranked by cost."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    category = require_code(category_code, field="category_code") if category_code else None
    _require_category_code(store, category)
    cap = _checked_limit(limit)
    cohort = _cohort(store, starts, ends, category, month_index)
    overdue = _open_overdue(store, ends, category)
    fleet_months = _cohort_fleet_months(
        _blank,
        cohort.values(),
        segments,
        union_keys=("assets", "kinds"),
        max_keys=("max_downtime_seconds",),
    )
    fleet_trend = _trend(fleet_months, labels)
    depots = _depot_register(store, "fleet")
    entries: list[dict[str, Any]] = []
    for depot in depots:
        code = str(depot["code"])
        months = cohort.get(code, [_blank() for _ in segments])
        trend = _trend(months, labels)
        done = _total(months, "done")
        cancelled = _total(months, "cancelled")
        resolved = done + cancelled
        rentable = int(depot["rentable_assets"])
        entry: dict[str, Any] = dict(
            depot_code=code,
            name=str(depot["name"]),
            active=bool(depot["active"]),
            fleet_assets=int(depot["fleet_assets"]),
            rentable_assets=rentable,
            months_touched=len(segments),
        )
        entry.update(
            scheduled=_total(months, "scheduled"),
            in_progress=_total(months, "in_progress"),
            done=done,
            cancelled=cancelled,
            resolved=resolved,
            open_orders=_total(months, "scheduled") + _total(months, "in_progress"),
            completion_rate_percent=_percent(done, resolved),
            cancellation_rate_percent=_percent(cancelled, resolved),
            open_cost_cents=_total(months, "open_cost_cents"),
            cancelled_cost_cents=_total(months, "cancelled_cost_cents"),
            average_done_cost_cents=(
                _rounded(Fraction(int(trend["done_cost_cents"]), done)) if done else None
            ),
            share_of_done_cost_percent=_percent(
                int(trend["done_cost_cents"]), int(fleet_trend["done_cost_cents"])
            ),
            cost_per_rentable_asset_cents=(
                _rounded(Fraction(int(trend["done_cost_cents"]), rentable)) if rentable else None
            ),
            downtime_seconds=_total(months, "downtime_seconds"),
            max_downtime_seconds=max(int(month["max_downtime_seconds"]) for month in months),
            assets=len(set().union(*(month["assets"] for month in months))),
            kinds=len(set().union(*(month["kinds"] for month in months))),
            **overdue.get(code, {"open_overdue": 0, "open_overdue_max_seconds": 0}),
            **trend,
        )
        entry["months"] = [_month_entry(months[pos], labels[pos]) for pos in range(len(segments))]
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries = _rank_entries(
        entries, lambda e: (-int(e["done_cost_cents"]), -int(e["orders"]), e["depot_code"])
    )
    fastest, _steepest = _finish_exact(entries, slope_key="_exact_slope_percent")
    direction_counts = _direction_counts(entries, DIRECTIONS)
    complete = _complete_flags(segments)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "months": [
            dict(
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                **_month_ints(fleet_months[pos], _FLEET_KEYS),
            )
            for pos, (year, month, _) in enumerate(segments)
        ],
        "depots": _select_entries(entries, code_key="depot_code", wanted=None, limit=cap)[0],
        "totals": {
            "orders": fleet_trend["orders"],
            **{key: _total(entries, key) for key in _TOTAL_KEYS},
            "completion_rate_percent": _percent(
                _total(entries, "done"), _total(entries, "resolved")
            ),
            "done_cost_cents": fleet_trend["done_cost_cents"],
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "depots": len(depots),
            "active_depots": sum(1 for depot in depots if depot["active"]),
            "depots_with_orders": sum(1 for e in entries if int(e["orders"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_cents_per_month": fleet_trend["slope_cents_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_depot": str(fastest["depot_code"]) if fastest else None,
            "highest_cost_depot": (
                str(entries[0]["depot_code"])
                if entries and int(entries[0]["done_cost_cents"]) > 0
                else None
            ),
        },
    }


depot_maintenance_trend = _rate_single_fn(
    depot_maintenance_trend_report,
    {"fleet_done_cost_cents": "done_cost_cents"},
    head=("category_code",),
    pick=True,
)


depot_maintenance_trend_rows = _scoped_rows_fn(
    "depot",
    "report is not a depot maintenance trend report",
    (
        "label",
        "orders",
        "scheduled",
        "in_progress",
        "done",
        "cancelled",
        "completion_rate_percent",
        "done_cost_cents",
        "open_cost_cents",
        "cancelled_cost_cents",
        "downtime_seconds",
        "max_downtime_seconds",
        "assets",
        "kinds",
    ),
)
