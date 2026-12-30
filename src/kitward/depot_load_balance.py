"""Depot load balance: how evenly work sits across the fleet's homes.

Load is busy time over a half-open window: booked seconds from
``confirmed``/``fulfilled`` lines plus maintenance seconds from
``scheduled``/``in_progress``/``done`` orders, merged per asset so
overlaps never double-count, busy time being their union. Only
rentable assets carry load or capacity; retired/lost are counted
beside the figures, and mid-window registrations contribute
capacity only from registration, intervals clipped the same way.
Home depot/category are current register values.

A depot's fair share is fleet busy time scaled by its capacity
share; the load index is its busy rate against the fleet's (100 is
exactly fair), bands and ranking on the exact fraction. No
capacity, or no fleet load, is ``unrated`` with index ``None``.
Excess busy days above fair share sum to the load that would move
for every depot to sit at 100; that sum over fleet busy time is
the imbalance percent behind the verdict. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.depot_load_balance_cohort import load as _load
from kitward.depot_load_balance_scoring import MAX_WINDOW_DAYS, Instant
from kitward.depot_load_balance_scoring import balance as _balance
from kitward.depot_load_balance_scoring import band as _band
from kitward.depot_load_balance_scoring import days as _days
from kitward.depot_load_balance_scoring import moment as _moment
from kitward.depot_load_balance_scoring import peak as _peak
from kitward.depot_load_balance_scoring import percent as _percent
from kitward.depot_load_balance_scoring import two_decimals as _two_decimals
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "depot_load_balance",
    "load_balance_report",
    "load_balance_rows",
]


def load_balance_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked depot load balance for the half-open window. Read-only.

    ``limit`` caps the ranked depot list after ranking; totals, the
    balance metrics and category rollups cover every depot.
    """
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000
    ):
        raise ValidationError("limit must be a whole number from 1 to 1000", code="bad_int")
    checked_limit = limit
    start, end = _ordered_window(starts_at, ends_at, _moment)
    if (end - start).days > MAX_WINDOW_DAYS:
        raise ValidationError("window must not exceed 3660 days", code="bad_window")
    start_text, end_text = format_instant(start), format_instant(end)

    category_filter: str | None = None
    if category_code is not None:
        category_filter = require_code(category_code, field="category_code")
        found = store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_filter,))
        if found is None:
            raise NotFoundError(f"no category {category_filter!r}", code="category_not_found")

    cohort = _load(store, start, end, start_text, end_text, category_filter)
    depots = cohort.depots
    depot_assets = cohort.depot_assets
    category_capacity = cohort.category_capacity
    excluded_not_in_service = cohort.excluded_not_in_service
    demand_lines = cohort.demand_lines
    maintenance_orders = cohort.maintenance_orders
    reservation_ids = cohort.reservation_ids
    depot_load = cohort.depot_load
    category_load = cohort.category_load
    depot_booked_intervals = cohort.depot_booked_intervals
    fleet_booked_intervals = cohort.fleet_booked_intervals
    fleet_capacity = cohort.fleet_capacity
    fleet_busy = cohort.fleet_busy
    fleet_booked = cohort.fleet_booked
    fleet_maintenance = cohort.fleet_maintenance

    entries: list[dict[str, Any]] = []
    rated: list[tuple[Fraction, dict[str, Any]]] = []
    for depot in depots:
        code = str(depot["code"])
        assets = depot_assets[code]
        load = depot_load[code]
        capacity = assets["capacity"]
        busy = load["busy"]
        index: Fraction | None = None
        if capacity > 0 and fleet_capacity > 0 and fleet_busy > 0:
            index = Fraction(busy * fleet_capacity * 100, capacity * fleet_busy)
        fair_busy = (
            Fraction(fleet_busy * capacity, fleet_capacity) if fleet_capacity > 0 else Fraction(0)
        )
        excess = Fraction(busy) - fair_busy
        band = _band(index, busy_seconds=busy)
        peak = _peak(depot_booked_intervals[code])
        reasons = [
            name
            for flag, name in (
                (not depot["active"], "inactive"),
                (capacity == 0, "no_capacity"),
                (capacity > 0 and fleet_busy == 0, "no_load"),
                (fleet_busy > 0 and busy == 0 and capacity > 0, "idle"),
                (band == "overloaded", "overloaded"),
                (band == "underloaded", "underloaded"),
                (busy > 0 and load["maintenance"] * 4 > busy, "maintenance_heavy"),
                (0 < assets["rentable"] <= peak, "peak_at_capacity"),
            )
            if flag
        ]
        entry: dict[str, Any] = {
            "depot_code": code,
            "depot_name": str(depot["name"]),
            "depot_active": bool(depot["active"]),
            "rank": None,
            "band": band,
            "rentable_asset_count": assets["rentable"],
            "unrentable_asset_count": assets["unrentable"],
            "capacity_seconds": capacity,
            "capacity_days": _days(Fraction(capacity)),
            "booked_seconds": load["booked"],
            "maintenance_seconds": load["maintenance"],
            "busy_seconds": busy,
            "busy_days": _days(Fraction(busy)),
            "idle_seconds": capacity - busy,
            "utilization_percent": _percent(Fraction(load["booked"]), Fraction(capacity)),
            "busy_percent": _percent(Fraction(busy), Fraction(capacity)),
            "capacity_share_percent": _percent(Fraction(capacity), Fraction(fleet_capacity)),
            "load_share_percent": _percent(Fraction(busy), Fraction(fleet_busy)),
            "load_index": _two_decimals(index) if index is not None else None,
            "fair_busy_days": _days(fair_busy),
            "excess_busy_days": _days(excess),
            "deviation_percent": _percent(excess, fair_busy),
            "demand_lines": demand_lines[code],
            "maintenance_orders": maintenance_orders[code],
            "peak_concurrent_booked": peak,
            "reasons": reasons,
            "_index": index,
            "_excess": excess,
        }
        entries.append(entry)
        if index is not None:
            rated.append((index, entry))

    rated.sort(key=lambda pair: (-pair[0], -pair[1]["busy_seconds"], pair[1]["depot_code"]))
    for position, (_index, entry) in enumerate(rated, start=1):
        entry["rank"] = position
    unrated = sorted((e for e in entries if e["rank"] is None), key=lambda e: e["depot_code"])
    ranked = [entry for _index, entry in rated] + unrated

    balance = _balance(rated, fleet_busy)
    for entry in entries:
        del entry["_index"]
        del entry["_excess"]

    by_category = []
    for category in sorted(category_capacity):
        cap, load = category_capacity[category], category_load[category]
        by_category.append(
            {
                "category_code": category,
                "capacity_seconds": cap,
                "booked_seconds": load["booked"],
                "maintenance_seconds": load["maintenance"],
                "busy_seconds": load["busy"],
                "idle_seconds": cap - load["busy"],
                "utilization_percent": _percent(Fraction(load["booked"]), Fraction(cap)),
                "busy_percent": _percent(Fraction(load["busy"]), Fraction(cap)),
                "load_share_percent": _percent(Fraction(load["busy"]), Fraction(fleet_busy)),
            }
        )

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "category_code": category_filter,
        "depots": ranked[:checked_limit] if checked_limit is not None else ranked,
        "by_category": by_category,
        "balance": balance,
        "totals": {
            "depot_count": len(depots),
            "rated_depot_count": len(rated),
            "rentable_asset_count": sum(e["rentable"] for e in depot_assets.values()),
            "unrentable_asset_count": sum(e["unrentable"] for e in depot_assets.values()),
            "excluded_not_in_service": excluded_not_in_service,
            "capacity_seconds": fleet_capacity,
            "booked_seconds": fleet_booked,
            "maintenance_seconds": fleet_maintenance,
            "busy_seconds": fleet_busy,
            "busy_days": _days(Fraction(fleet_busy)),
            "idle_seconds": fleet_capacity - fleet_busy,
            "utilization_percent": _percent(Fraction(fleet_booked), Fraction(fleet_capacity)),
            "busy_percent": _percent(Fraction(fleet_busy), Fraction(fleet_capacity)),
            "demand_lines": sum(demand_lines.values()),
            "reservations": len(reservation_ids),
            "maintenance_orders": sum(maintenance_orders.values()),
            "peak_concurrent_booked": _peak(fleet_booked_intervals),
        },
    }


def depot_load_balance(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's load row, keeping its fleet rank and the verdict."""
    code = require_code(depot_code, field="depot_code")
    report = load_balance_report(store, starts_at, ends_at)
    for entry in report["depots"]:
        if entry["depot_code"] == code:
            return {
                **entry,
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "verdict": report["balance"]["verdict"],
                "imbalance_percent": report["balance"]["imbalance_percent"],
            }
    raise NotFoundError(f"no depot with code {code!r}", code="depot_not_found")


def load_balance_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one scalar row per depot for CSV/table.

    Foreign mappings are refused rather than guessed at.
    """
    depots = report.get("depots") if isinstance(report, Mapping) else None
    if not isinstance(depots, list) or not all(
        isinstance(entry, Mapping) and "depot_code" in entry and "load_index" in entry
        for entry in depots
    ):
        raise ValidationError("report is not a load balance report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in depots:
        row = {key: value for key, value in entry.items() if key != "reasons"}
        reasons = entry.get("reasons")
        row["reasons"] = (
            ",".join(str(reason) for reason in reasons) if isinstance(reasons, list) else ""
        )
        rows.append(row)
    return rows
