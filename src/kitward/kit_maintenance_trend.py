"""Kit maintenance trend: is each kit's workshop bill rising?

Orders are counted in the UTC month their window starts, whenever
created or finished. An order belongs to every kit containing its
asset under the current register, so a shared component's bill
counts in each of its kits: fleet figures are kit-attributed, with
``distinct_orders`` and ``distinct_done_cost_cents`` counting each
order on a kitted asset once beside them. Money stays apart by
outcome: done cost is spent, open cost is booked, cancelled cost
is shown beside them, never netted away. Downtime is the booked
window of every non-cancelled order; completion is done over
resolved (done plus cancelled), so open orders neither pass nor
fail yet. Orders still open past their booked end at the window
end are the chase list beside the trend, whenever they started.

Trend reads monthly done cost zero-filled -- a silent month really
spent nothing -- with an exact least-squares slope judged against
mean monthly done cost: ``strong_worsening`` at five percent a
month, ``worsening`` at one, improvements mirrored, ``stable``
between, under two ordered months ``insufficient_data``, orders
without finished cost ``no_done_cost``, never ordered
``no_orders``. Every kit zero-filled, empty included; ``kit_code``
lists one kit at fleet rank, totals cover all. Ten-year cap;
``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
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
from kitward.depot_maintenance_trend_reading import month_entry as _month_entry
from kitward.depot_maintenance_trend_reading import trend as _trend
from kitward.kit_maintenance_trend_cohort import book as _book
from kitward.kit_maintenance_trend_cohort import cohort as _cohort
from kitward.kit_maintenance_trend_cohort import open_overdue as _open_overdue
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import flags
from kitward.validation import require_code

__all__ = [
    "Instant",
    "_book",
    "kit_maintenance_trend",
    "kit_maintenance_trend_report",
    "kit_maintenance_trend_rows",
]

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
    """Deterministic flags beside one kit's maintenance figures."""
    direction = str(entry["direction"])
    if direction == "no_orders":
        reasons = ["no_orders"]
    else:
        resolved = int(entry["resolved"])
        checks = [
            (direction in ("strong_worsening", "worsening"), "cost_worsening"),
            (direction in ("strong_improvement", "improving"), "cost_improving"),
            (direction == "no_done_cost", "no_done_cost"),
            (resolved >= 4 and int(entry["cancelled"]) * 4 >= resolved, "high_cancellation"),
            (int(entry["max_downtime_seconds"]) >= _SEVERE_DOWNTIME_SECONDS, "severe_downtime"),
            (int(entry["assets"]) == 1 and int(entry["orders"]) >= 4, "single_asset"),
        ]
        reasons = flags(checks)
    if int(entry["open_overdue"]) > 0:
        reasons.append("open_overdue")
    if entry["empty"]:
        reasons.append("empty")
    if int(entry["unrentable_components"]) > 0:
        reasons.append("unrentable_component")
    return reasons


def kit_maintenance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Maintenance trend per kit; read-only, zero-filled, ranked by cost."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    cap = _checked_limit(limit)
    wanted = require_code(kit_code, field="kit_code") if kit_code is not None else None
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    cohort, distinct_months = _cohort(store, starts, ends, month_index, components, kits_of_asset)
    overdue, distinct_overdue = _open_overdue(store, ends, components, kits_of_asset)
    fleet_months = _cohort_fleet_months(
        _blank,
        cohort.values(),
        segments,
        union_keys=("assets", "kinds"),
        max_keys=("max_downtime_seconds",),
    )
    fleet_trend = _trend(fleet_months, labels)
    entries: list[dict[str, Any]] = []
    for kit in kits:
        kit_id = int(kit["id"])
        members = components[kit_id]
        months = cohort[kit_id]
        trend = _trend(months, labels)
        done = _total(months, "done")
        cancelled = _total(months, "cancelled")
        resolved = done + cancelled
        entry: dict[str, Any] = {
            **_kit_entry_head(kit, members),
            "months_touched": len(segments),
        }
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
            cost_per_component_cents=(
                _rounded(Fraction(int(trend["done_cost_cents"]), len(members))) if members else None
            ),
            downtime_seconds=_total(months, "downtime_seconds"),
            max_downtime_seconds=max(int(month["max_downtime_seconds"]) for month in months),
            assets=len(set().union(*(month["assets"] for month in months))),
            kinds=len(set().union(*(month["kinds"] for month in months))),
            **overdue[kit_id],
            **trend,
        )
        entry["months"] = [_month_entry(months[pos], labels[pos]) for pos in range(len(segments))]
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries = _rank_entries(
        entries, lambda e: (-int(e["done_cost_cents"]), -int(e["orders"]), e["kit_code"])
    )
    fastest, _steepest = _finish_exact(entries, slope_key="_exact_slope_percent")
    direction_counts = _direction_counts(entries, DIRECTIONS)
    complete = _complete_flags(segments)
    shown, _truncated = _select_entries(entries, code_key="kit_code", wanted=wanted, limit=cap)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "kit_code": wanted,
        "months": [
            dict(
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                distinct_orders=int(distinct_months[pos]["orders"]),
                distinct_done_cost_cents=int(distinct_months[pos]["done_cost_cents"]),
                **_month_ints(fleet_months[pos], _FLEET_KEYS),
            )
            for pos, (year, month, _) in enumerate(segments)
        ],
        "kits": shown,
        "totals": {
            "orders": fleet_trend["orders"],
            "distinct_orders": _total(distinct_months, "orders"),
            **{key: _total(entries, key) for key in _TOTAL_KEYS},
            "distinct_open_overdue": distinct_overdue,
            "completion_rate_percent": _percent(
                _total(entries, "done"), _total(entries, "resolved")
            ),
            "done_cost_cents": fleet_trend["done_cost_cents"],
            "distinct_done_cost_cents": _total(distinct_months, "done_cost_cents"),
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "kits": len(entries),
            "kits_with_orders": sum(1 for e in entries if int(e["orders"]) > 0),
            "empty_kits": sum(1 for e in entries if e["empty"]),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_cents_per_month": fleet_trend["slope_cents_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_kit": str(fastest["kit_code"]) if fastest else None,
            "highest_cost_kit": (
                str(entries[0]["kit_code"])
                if entries and int(entries[0]["done_cost_cents"]) > 0
                else None
            ),
        },
    }


kit_maintenance_trend = _rate_single_fn(
    kit_maintenance_trend_report, {"fleet_done_cost_cents": "done_cost_cents"}, exists=True
)


kit_maintenance_trend_rows = _scoped_rows_fn(
    "kit",
    "report is not a kit maintenance trend report",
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
    entry_fields=("kit_code", "components", "empty", "rank", "direction"),
)
