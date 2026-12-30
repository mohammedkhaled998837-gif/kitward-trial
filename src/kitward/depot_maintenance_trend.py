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
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.category_demand_trend import (
    _percent,
)
from kitward.depot_maintenance_trend_reading import DIRECTIONS
from kitward.depot_maintenance_trend_reading import ROWS_KEYS as _ROWS_KEYS
from kitward.depot_maintenance_trend_reading import blank as _blank
from kitward.depot_maintenance_trend_reading import cohort as _cohort
from kitward.depot_maintenance_trend_reading import entry_fields as _entry_fields
from kitward.depot_maintenance_trend_reading import month_entry as _month_entry
from kitward.depot_maintenance_trend_reading import open_overdue as _open_overdue
from kitward.depot_maintenance_trend_reading import reasons as _reasons
from kitward.depot_maintenance_trend_reading import trend as _trend
from kitward.depot_trend_report import depot_rate_report_fn, rate_totals_tail
from kitward.scoped_trend_support import MAINTENANCE_FLEET_KEYS as _FLEET_KEYS
from kitward.scoped_trend_support import MAINTENANCE_TOTAL_KEYS as _TOTAL_KEYS
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries

__all__ = [
    "DIRECTIONS",
    "Instant",
    "depot_maintenance_trend",
    "depot_maintenance_trend_report",
    "depot_maintenance_trend_rows",
]

Instant = datetime | str


def _entries(
    depots: Any,
    _shapes: Any,
    cohort: Any,
    overdue: Any,
    labels: Any,
    fleet_trend: Any,
    _fleet_months: Any,
    segments: Any,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for depot in depots:
        code = str(depot["code"])
        months = cohort.get(code, [_blank() for _ in segments])
        trend = _trend(months, labels)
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
            _entry_fields(
                months,
                trend,
                fleet_trend,
                overdue.get(code, {"open_overdue": 0, "open_overdue_max_seconds": 0}),
                cost_per_key="cost_per_rentable_asset_cents",
                cost_per_divisor=rentable,
            )
        )
        entry["months"] = [_month_entry(months[pos], labels[pos]) for pos in range(len(segments))]
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries, lambda e: (-int(e["done_cost_cents"]), -int(e["orders"]), e["depot_code"])
    )


def _month(_pos: int, fleet: dict[str, Any]) -> dict[str, Any]:
    return dict(**_month_ints(fleet, _FLEET_KEYS))


def _totals(ctx: dict[str, Any]) -> dict[str, Any]:
    entries, _cohort, fleet_trend = ctx["entries"], ctx["cohort"], ctx["fleet_trend"]
    return {
        "orders": fleet_trend["orders"],
        **{key: _total(entries, key) for key in _TOTAL_KEYS},
        "completion_rate_percent": _percent(_total(entries, "done"), _total(entries, "resolved")),
        "done_cost_cents": fleet_trend["done_cost_cents"],
        **rate_totals_tail(
            ctx,
            with_key="depots_with_orders",
            with_count=sum(1 for e in entries if int(e["orders"]) > 0),
            unattributed_key=None,
            unattributed_value=None,
            slope_name="fleet_slope_cents_per_month",
            highest_name="highest_cost_depot",
            highest_value=(
                str(entries[0]["depot_code"])
                if entries and int(entries[0]["done_cost_cents"]) > 0
                else None
            ),
        ),
    }


depot_maintenance_trend_report, depot_maintenance_trend, depot_maintenance_trend_rows = (
    depot_rate_report_fn(
        name="depot_maintenance_trend_report",
        doc="Maintenance trend per depot; read-only, zero-filled, ranked by cost.",
        blank=_blank,
        cohort_fn=_cohort,
        extra_fn=_open_overdue,
        fleet_kwargs=dict(union_keys=("assets", "kinds"), max_keys=("max_downtime_seconds",)),
        trend_fn=_trend,
        entries_fn=_entries,
        event_key=None,
        slope_key="_exact_slope_percent",
        directions=DIRECTIONS,
        head_extra={},
        month_fn=_month,
        totals_fn=_totals,
        single_map={"fleet_done_cost_cents": "done_cost_cents"},
        rows_message="report is not a depot maintenance trend report",
        rows_keys=_ROWS_KEYS,
    )
)
