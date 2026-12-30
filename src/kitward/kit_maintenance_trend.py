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
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.depot_maintenance_trend_reading import DIRECTIONS
from kitward.depot_maintenance_trend_reading import ROWS_KEYS as _ROWS_KEYS
from kitward.depot_maintenance_trend_reading import blank as _blank
from kitward.depot_maintenance_trend_reading import entry_fields as _entry_fields
from kitward.depot_maintenance_trend_reading import month_entry as _month_entry
from kitward.depot_maintenance_trend_reading import trend as _trend
from kitward.kit_maintenance_trend_cohort import book as _book
from kitward.kit_maintenance_trend_cohort import cohort as _cohort
from kitward.kit_maintenance_trend_cohort import open_overdue as _open_overdue
from kitward.scoped_trend_support import MAINTENANCE_FLEET_KEYS as _FLEET_KEYS
from kitward.scoped_trend_support import MAINTENANCE_TOTAL_KEYS as _TOTAL_KEYS
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import finish_exact_counts as _finish_exact_counts
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.timeparse import format_instant
from kitward.trend_support import TrendCall, maintenance_reasons, trend_report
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


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one kit's maintenance figures."""
    return maintenance_reasons(
        entry,
        tail_extra=(["unrentable_component"] if int(entry["unrentable_components"]) > 0 else []),
    )


@trend_report("kit_code", "limit")
def kit_maintenance_trend_report(call: TrendCall) -> dict[str, Any]:
    """Maintenance trend per kit; read-only, zero-filled, ranked by cost."""
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    kit_code, limit = call.kit_code, call.limit
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    cap = _checked_limit(limit)
    wanted = require_code(kit_code, field="kit_code") if kit_code is not None else None
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    cohort, distinct_months = _cohort(store, starts, ends, month_index, components, kits_of_asset)
    overdue, distinct_overdue = _open_overdue(store, ends, components, kits_of_asset)
    fleet_months = _cohort_fleet_months(
        _blank,
        cohort.values(),
        [{"year": year, "month": month, "seconds": seconds} for year, month, seconds in segments],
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
        entry: dict[str, Any] = {
            **_kit_entry_head(kit, members),
            "months_touched": len(segments),
        }
        entry.update(
            _entry_fields(
                months,
                trend,
                fleet_trend,
                overdue[kit_id],
                cost_per_key="cost_per_component_cents",
                cost_per_divisor=len(members),
            )
        )
        entry["months"] = [_month_entry(months[pos], labels[pos]) for pos in range(len(segments))]
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries = _rank_entries(
        entries, lambda e: (-int(e["done_cost_cents"]), -int(e["orders"]), e["kit_code"])
    )
    fastest, _steepest, direction_counts = _finish_exact_counts(
        entries, DIRECTIONS, slope_key="_exact_slope_percent"
    )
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
    _ROWS_KEYS,
    entry_fields=("kit_code", "components", "empty", "rank", "direction"),
)
