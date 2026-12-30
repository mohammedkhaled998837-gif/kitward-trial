"""Category maintenance trend: is each category's workshop bill rising?

Orders are counted in the UTC month their window starts, whenever
created or finished, in the asset's current category, so category
months sum to the fleet exactly; ``depot_code`` narrows to assets
currently homed at that depot (current register values, the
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
``no_orders``. Every category zero-filled, empty included.
Ten-year cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.category_demand_trend import (
    MONTH_NAMES,
    _checked_limit,
    _full_month_seconds,
    _percent,
    _rounded,
)
from kitward.category_maintenance_trend_cohort import cohort as _cohort
from kitward.category_maintenance_trend_cohort import open_overdue as _open_overdue
from kitward.depot_maintenance_trend_reading import DIRECTIONS
from kitward.depot_maintenance_trend_reading import blank as _blank
from kitward.depot_maintenance_trend_reading import month_entry as _month_entry
from kitward.depot_maintenance_trend_reading import trend as _trend
from kitward.errors import NotFoundError
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import flags
from kitward.validation import require_code

Instant = datetime | str
_SEVERE_DOWNTIME_SECONDS = 14 * 86400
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


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one category's maintenance figures."""
    direction = str(entry["direction"])
    if direction == "no_orders":
        reasons = ["no_orders"]
        if int(entry["rentable_assets"]) == 0:
            reasons.append("no_rentable_assets")
    else:
        resolved = int(entry["resolved"])
        checks = [
            (direction in ("strong_worsening", "worsening"), "cost_worsening"),
            (direction in ("strong_improvement", "improving"), "cost_improving"),
            (direction == "no_done_cost", "no_done_cost"),
            (resolved >= 4 and int(entry["cancelled"]) * 4 >= resolved, "high_cancellation"),
            (int(entry["max_downtime_seconds"]) >= _SEVERE_DOWNTIME_SECONDS, "severe_downtime"),
            (int(entry["assets"]) == 1 and int(entry["orders"]) >= 4, "single_asset"),
            (int(entry["rentable_assets"]) == 0, "no_rentable_assets"),
        ]
        reasons = flags(checks)
    if int(entry["open_overdue"]) > 0:
        reasons.append("open_overdue")
    if entry["empty"]:
        reasons.append("empty")
    return reasons


def category_maintenance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Maintenance trend per category; read-only, zero-filled, by cost."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    depot = require_code(depot_code, field="depot_code") if depot_code else None
    if depot and store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot,)) is None:
        raise NotFoundError(f"no depot with code {depot!r}", code="depot_not_found")
    cap = _checked_limit(limit)
    cohort = _cohort(store, starts, ends, depot, month_index)
    overdue = _open_overdue(store, ends, depot)
    fleet_months = [_blank() for _ in segments]
    for months in cohort.values():
        for pos, month in enumerate(months):
            for key, value in month.items():
                if key in ("assets", "kinds"):
                    fleet_months[pos][key] |= value
                elif key == "max_downtime_seconds":
                    fleet_months[pos][key] = max(int(fleet_months[pos][key]), int(value))
                else:
                    fleet_months[pos][key] += value
    fleet_trend = _trend(fleet_months, labels)
    categories = store.fetch_all(
        "SELECT categories.code AS code, categories.name AS name, "
        "COUNT(assets.id) AS fleet_assets, "
        "COALESCE(SUM(CASE WHEN assets.status NOT IN ('retired', 'lost') "
        "THEN 1 ELSE 0 END), 0) AS rentable_assets "
        "FROM categories LEFT JOIN assets ON assets.category_id = categories.id "
        "GROUP BY categories.id ORDER BY categories.code"
    )
    entries: list[dict[str, Any]] = []
    for category in categories:
        code = str(category["code"])
        months = cohort.get(code, [_blank() for _ in segments])
        trend = _trend(months, labels)
        done = _total(months, "done")
        cancelled = _total(months, "cancelled")
        resolved = done + cancelled
        rentable = int(category["rentable_assets"])
        fleet_assets = int(category["fleet_assets"])
        entry: dict[str, Any] = dict(
            category_code=code,
            name=str(category["name"]),
            fleet_assets=fleet_assets,
            rentable_assets=rentable,
            empty=fleet_assets == 0,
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
    entries.sort(key=lambda e: (-int(e["done_cost_cents"]), -int(e["orders"]), e["category_code"]))
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    fastest, _steepest = _finish_exact(entries, slope_key="_exact_slope_percent")
    direction_counts = _direction_counts(entries, DIRECTIONS)
    complete = [
        exposure[pos] == _full_month_seconds(year, month)
        for pos, (year, month, _) in enumerate(segments)
    ]
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "depot_code": depot,
        "months": [
            dict(
                year=year,
                month=month,
                name=MONTH_NAMES[month - 1],
                label=labels[pos],
                exposure_seconds=exposure[pos],
                complete=complete[pos],
                **_month_ints(fleet_months[pos], _FLEET_KEYS),
            )
            for pos, (year, month, _) in enumerate(segments)
        ],
        "categories": entries[:cap] if cap is not None else entries,
        "totals": {
            "orders": fleet_trend["orders"],
            **{key: _total(entries, key) for key in _TOTAL_KEYS},
            "completion_rate_percent": _percent(
                _total(entries, "done"), _total(entries, "resolved")
            ),
            "done_cost_cents": fleet_trend["done_cost_cents"],
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "categories": len(categories),
            "categories_with_orders": sum(1 for e in entries if int(e["orders"]) > 0),
            "empty_categories": sum(1 for e in entries if e["empty"]),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_cents_per_month": fleet_trend["slope_cents_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_category": str(fastest["category_code"]) if fastest else None,
            "highest_cost_category": (
                str(entries[0]["category_code"])
                if entries and int(entries[0]["done_cost_cents"]) > 0
                else None
            ),
        },
    }


category_maintenance_trend = _rate_single_fn(
    category_maintenance_trend_report,
    {"fleet_done_cost_cents": "done_cost_cents"},
    head=("depot_code",),
    pick=True,
)


category_maintenance_trend_rows = _scoped_rows_fn(
    "category",
    "report is not a category maintenance trend report",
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
    entries_key="categories",
)
