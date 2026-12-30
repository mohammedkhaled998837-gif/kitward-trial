"""Customer maintenance trend: whose hires precede workshop bills?

Orders name an asset, never a customer, so each order attributes
to the customer whose returned rental most recently held that
asset before it starts, provided the return was within ninety
days and the asset did not go out again in between. Association,
not causation: routine servicing after a careful hire attributes
like damage repair after a rough one. Orders with no such return
are unattributed, shown beside the totals, never invented.

Orders count in their UTC start month; done/open/cancelled money
stays apart, never netted; downtime is the booked window of
non-cancelled orders; completion is done over resolved. Open
orders past their booked end at the window end are the chase list
beside the trend, same attribution. Returns in the window are the
denominator context (depot/category narrow returns by first line,
orders by current register values -- the documented limit).
Trend is monthly attributed done cost zero-filled, exact slope
against the mean: ``strong_worsening`` at five percent a month,
``worsening`` at one, mirrored improvements, ``stable`` between,
under two ordered months ``insufficient_data``, no finished cost
``no_done_cost``, never ordered ``no_orders``. Every customer
zero-filled, blocked flagged; ``limit`` caps the list only;
ten-year cap. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.customer_late_trend import _scope_filter
from kitward.customer_maintenance_trend_cohort import (
    ATTRIBUTION_DAYS as _ATTRIBUTION_DAYS,
)
from kitward.customer_maintenance_trend_cohort import (
    OPEN as _OPEN,
)
from kitward.customer_maintenance_trend_cohort import (
    attribute as _attribute,
)
from kitward.customer_maintenance_trend_cohort import (
    hire_history as _hire_history,
)
from kitward.customer_maintenance_trend_cohort import (
    month as _month,
)
from kitward.customer_maintenance_trend_cohort import (
    orders as _orders,
)
from kitward.customer_maintenance_trend_entry import (
    customer_entries as _customer_entries,
)
from kitward.depot_maintenance_trend_reading import trend as _trend
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

__all__ = [
    "Instant",
    "customer_maintenance_trend",
    "customer_maintenance_trend_report",
    "customer_maintenance_trend_rows",
]

Instant = datetime | str
_FLEET_KEYS = ("orders", "done", "cancelled", "done_cost_cents", "downtime_seconds", "returns")
_TOTAL_KEYS: tuple[str, ...] = ("scheduled", "in_progress", "done", "cancelled", "resolved")
_TOTAL_KEYS += ("open_orders",)
_TOTAL_KEYS += ("open_cost_cents", "cancelled_cost_cents", "downtime_seconds", "open_overdue")
_TOTAL_KEYS += ("returns",)


def customer_maintenance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Maintenance trend per customer; read-only, zero-filled, by cost."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    codes = {"customer": customer_code, "depot": depot_code, "category": category_code}
    scopes = {
        name: _scope_filter(
            store, codes[name], table=table, field=f"{name}_code", error=f"{name}_not_found"
        )
        for name, table in (
            ("customer", "customers"),
            ("depot", "depots"),
            ("category", "categories"),
        )
    }
    wanted, depot, category = scopes["customer"], scopes["depot"], scopes["category"]
    cap = _checked_limit(limit)
    cohort = _orders(store, starts, ends, overdue_only=False)
    overdue_orders = _orders(store, starts, ends, overdue_only=True)
    earliest = min([starts, *(o["starts_at"] for o in cohort + overdue_orders)])
    bound = earliest - timedelta(days=_ATTRIBUTION_DAYS)
    returns_by_asset, checkouts_by_asset, returned_rows = _hire_history(store, bound, ends)

    def in_scope(order: Mapping[str, Any]) -> bool:
        return (depot is None or order["depot_code"] == depot) and (
            category is None or order["category_code"] == category
        )

    per_customer: dict[str, list[dict[str, Any]]] = {}
    unattributed = dict(orders=0, done=0, done_cost_cents=0, open_overdue=0)
    for order in cohort:
        if not in_scope(order):
            continue
        follow = _attribute(order, returns_by_asset, checkouts_by_asset)
        if follow is None:
            unattributed["orders"] += 1
            if order["status"] == "done":
                unattributed["done"] += 1
                unattributed["done_cost_cents"] += int(order["cost_cents"])
            continue
        months = per_customer.setdefault(str(follow["customer_code"]), [_month() for _ in segments])
        month = months[month_index[(order["starts_at"].year, order["starts_at"].month)]]
        month["orders"] += 1
        month[order["status"]] += 1
        month["assets"].add(order["asset_code"])
        month["kinds"].add(order["kind"])
        month["rentals"].add(int(follow["rental_id"]))
        cost = int(order["cost_cents"])
        if order["status"] == "done":
            month["done_cost_cents"] += cost
            month["max_done_cost_cents"] = max(int(month["max_done_cost_cents"]), cost)
        elif order["status"] in _OPEN:
            month["open_cost_cents"] += cost
        else:
            month["cancelled_cost_cents"] += cost
        if order["status"] != "cancelled":
            downtime = int((order["ends_at"] - order["starts_at"]).total_seconds())
            month["downtime_seconds"] += downtime
            month["max_downtime_seconds"] = max(int(month["max_downtime_seconds"]), downtime)
    overdue: dict[str, dict[str, int]] = {}
    for order in overdue_orders:
        if not in_scope(order):
            continue
        follow = _attribute(order, returns_by_asset, checkouts_by_asset)
        if follow is None:
            unattributed["open_overdue"] += 1
            continue
        chase = overdue.setdefault(
            str(follow["customer_code"]), {"open_overdue": 0, "open_overdue_max_seconds": 0}
        )
        seconds = int((ends - order["ends_at"]).total_seconds())
        chase["open_overdue"] += 1
        chase["open_overdue_max_seconds"] = max(chase["open_overdue_max_seconds"], seconds)
    # Returns in the window, narrowed by first line like the damage trend.
    first_line: dict[int, Any] = {}
    for row in returned_rows:
        first_line.setdefault(int(row["rental_id"]), row)
    for row in first_line.values():
        returned_at = parse_instant(str(row["returned_at"]), field="returned_at")
        if not starts <= returned_at < ends:
            continue
        if depot is not None and row["depot_code"] != depot:
            continue
        if category is not None and row["category_code"] != category:
            continue
        months = per_customer.setdefault(str(row["customer_code"]), [_month() for _ in segments])
        months[month_index[(returned_at.year, returned_at.month)]]["returns"] += 1

    fleet_months = _cohort_fleet_months(
        _month,
        per_customer.values(),
        segments,
        union_keys=("assets", "kinds", "rentals"),
        max_keys=("max_downtime_seconds", "max_done_cost_cents"),
    )
    fleet_trend = _trend(fleet_months, labels)
    customers = store.fetch_all("SELECT code, blocked FROM customers ORDER BY code")
    entries, direction_counts, fastest = _customer_entries(
        customers,
        per_customer,
        labels=labels,
        fleet_trend=fleet_trend,
        overdue=overdue,
    )
    complete = _complete_flags(segments)
    listed, _truncated = _select_entries(
        entries, code_key="customer_code", wanted=wanted, limit=cap
    )
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "customer_code": wanted,
        "depot_code": depot,
        "category_code": category,
        "attribution_days": _ATTRIBUTION_DAYS,
        "months": [
            dict(
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                **_month_ints(fleet_months[pos], _FLEET_KEYS),
            )
            for pos, (year, month, _) in enumerate(segments)
        ],
        "customers": listed,
        "totals": {
            "orders": fleet_trend["orders"],
            **{key: _total(entries, key) for key in _TOTAL_KEYS},
            "completion_rate_percent": _percent(
                _total(entries, "done"), _total(entries, "resolved")
            ),
            "done_cost_cents": fleet_trend["done_cost_cents"],
            "attributed_rentals": len(set().union(*(m["rentals"] for m in fleet_months))),
            **{f"unattributed_{key}": value for key, value in unattributed.items()},
            "all_orders": int(fleet_trend["orders"]) + unattributed["orders"],
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "customers": len(customers),
            "customers_with_orders": sum(1 for e in entries if int(e["orders"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_cents_per_month": fleet_trend["slope_cents_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_customer": str(fastest["customer_code"]) if fastest else None,
            "highest_cost_customer": (
                str(entries[0]["customer_code"])
                if entries and int(entries[0]["done_cost_cents"]) > 0
                else None
            ),
        },
    }


customer_maintenance_trend = _rate_single_fn(
    customer_maintenance_trend_report,
    {"attribution_days": None, "fleet_done_cost_cents": "done_cost_cents"},
    head=("depot_code", "category_code"),
    raw=True,
)


customer_maintenance_trend_rows = _scoped_rows_fn(
    "customer", "report is not a customer maintenance trend"
)
