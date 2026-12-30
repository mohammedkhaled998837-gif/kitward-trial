"""Depot capacity by category, against caller-supplied limits.

How many generators fit at the north depot is a fact about the yard,
not about a rental, so the limits live with the caller like discount
codes do: every call takes a mapping of depot code to category code
to the most assets of that category the depot should hold, for
example::

    {"NORTH": {"POWER": 12, "LIFT": 4}, "SOUTH": {"POWER": 6}}

A depot or category absent from the mapping is unlimited, which the
report states as ``limit: None`` rather than inventing a number; a
limit of zero is a real limit meaning "none of these here". Naming a
depot or category that does not exist is a typed error, so a mistyped
code cannot masquerade as an empty yard.

What counts against capacity is a live asset whose home is the depot:
status ``available`` or ``maintenance``. Retired and lost assets hold
no shelf space and are excluded. An asset out on rental still counts
at home, because home is where it returns to; capacity here is about
the fleet a depot is responsible for, not who is physically in the
yard at one instant.

The projection applies live transfers (``planned`` or ``in_transit``;
received ones already show in the current counts and cancelled ones
never happen). Each asset is projected to the destination of its
latest live transfer, so a chained pair of moves lands the asset at
its final depot exactly once and the projected fleet total always
equals the current one. ``transfers_in`` and ``transfers_out`` name
the assets whose projected home differs from their current one.

Headroom is ``limit - current`` and goes negative when a depot is
over capacity; ``over_by`` is the positive excess. Depot and fleet
totals sum limits only over the categories that have one, and pair
them with ``limited_current`` / ``limited_projected`` so headroom is
never computed against assets no limit governs. The report is
read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.depot_capacity_limits import validate_limits
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.trend_support import percent as _percent

__all__ = [
    "COUNTED_STATUSES",
    "LIVE_TRANSFER_STATUSES",
    "capacity_report",
    "capacity_rows",
    "validate_limits",
]

# Statuses that hold shelf space at their home depot.
COUNTED_STATUSES = ("available", "maintenance")
# Transfer statuses that will still move the asset.
LIVE_TRANSFER_STATUSES = ("planned", "in_transit")


def _current_counts(store: Store) -> dict[tuple[int, int], dict[str, int]]:
    """Live assets per (depot, category), split by counted status."""
    counts: dict[tuple[int, int], dict[str, int]] = {}
    rows = store.fetch_all(
        "SELECT depot_id, category_id, status, COUNT(*) AS n FROM assets "
        "WHERE status IN (?, ?) GROUP BY depot_id, category_id, status",
        COUNTED_STATUSES,
    )
    for row in rows:
        key = (int(row["depot_id"]), int(row["category_id"]))
        by_status = counts.setdefault(key, {status: 0 for status in COUNTED_STATUSES})
        by_status[str(row["status"])] = int(row["n"])
    return counts


def _projected(
    store: Store,
) -> tuple[
    dict[tuple[int, int], int], dict[tuple[int, int], list[str]], dict[tuple[int, int], list[str]]
]:
    """Projected counts plus the asset codes moving in and out.

    One row per live asset: its home depot, category, and the
    destination of its latest live transfer (latest window end, then
    latest id) when it has one.
    """
    rows = store.fetch_all(
        "SELECT assets.code AS code, assets.depot_id AS depot_id, "
        "assets.category_id AS category_id, latest.to_depot_id AS to_depot_id "
        "FROM assets LEFT JOIN transfers latest ON latest.id = ("
        "SELECT candidate.id FROM transfers candidate "
        "WHERE candidate.asset_id = assets.id AND candidate.status IN (?, ?) "
        "ORDER BY candidate.ends_at DESC, candidate.id DESC LIMIT 1"
        ") WHERE assets.status IN (?, ?) ORDER BY assets.code",
        (*LIVE_TRANSFER_STATUSES, *COUNTED_STATUSES),
    )
    projected: dict[tuple[int, int], int] = {}
    moving_in: dict[tuple[int, int], list[str]] = {}
    moving_out: dict[tuple[int, int], list[str]] = {}
    for row in rows:
        home = int(row["depot_id"])
        category = int(row["category_id"])
        destination = home if row["to_depot_id"] is None else int(row["to_depot_id"])
        key = (destination, category)
        projected[key] = projected.get(key, 0) + 1
        if destination != home:
            moving_in.setdefault(key, []).append(str(row["code"]))
            moving_out.setdefault((home, category), []).append(str(row["code"]))
    return projected, moving_in, moving_out


def _category_row(
    category: dict[str, Any],
    limit: int | None,
    by_status: dict[str, int],
    projected: int,
    in_codes: list[str],
    out_codes: list[str],
) -> dict[str, Any]:
    current = sum(by_status.values())
    return {
        "category_code": str(category["code"]),
        "category_name": str(category["name"]),
        "limit": limit,
        "current": current,
        "current_by_status": {status: by_status[status] for status in COUNTED_STATUSES},
        "transfers_in": len(in_codes),
        "transfers_in_codes": in_codes,
        "transfers_out": len(out_codes),
        "transfers_out_codes": out_codes,
        "projected": projected,
        "headroom": None if limit is None else limit - current,
        "projected_headroom": None if limit is None else limit - projected,
        "over_by": 0 if limit is None else max(0, current - limit),
        "projected_over_by": 0 if limit is None else max(0, projected - limit),
        "over_capacity": limit is not None and current > limit,
        "projected_over_capacity": limit is not None and projected > limit,
        "utilisation_percent": None if limit is None else _percent(current, limit),
        "projected_utilisation_percent": None if limit is None else _percent(projected, limit),
    }


def _totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum category rows, keeping limited and unlimited assets apart."""
    limited = [row for row in rows if row["limit"] is not None]
    limit = sum(row["limit"] for row in limited) if limited else None
    limited_current = sum(row["current"] for row in limited)
    limited_projected = sum(row["projected"] for row in limited)
    return {
        "limit": limit,
        "current": sum(row["current"] for row in rows),
        "limited_current": limited_current,
        "transfers_in": sum(row["transfers_in"] for row in rows),
        "transfers_out": sum(row["transfers_out"] for row in rows),
        "projected": sum(row["projected"] for row in rows),
        "limited_projected": limited_projected,
        "headroom": None if limit is None else limit - limited_current,
        "projected_headroom": None if limit is None else limit - limited_projected,
        "over_capacity_categories": [row["category_code"] for row in rows if row["over_capacity"]],
        "projected_over_capacity_categories": [
            row["category_code"] for row in rows if row["projected_over_capacity"]
        ],
    }


def capacity_report(store: Store, limits: Mapping[str, Mapping[str, int]]) -> dict[str, Any]:
    """Current and projected depot occupancy against ``limits``.

    Every registered depot appears, active or not, in code order. A
    category row appears when it has a limit at that depot or holds
    (or will hold) a counted asset there; untouched unlimited
    categories are omitted rather than zero-filled. Read-only.
    """
    checked = validate_limits(store, limits)
    depots = store.fetch_all("SELECT id, code, name, active FROM depots ORDER BY code")
    categories = store.fetch_all("SELECT id, code, name FROM categories ORDER BY code")
    current = _current_counts(store)
    projected, moving_in, moving_out = _projected(store)

    depot_reports: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    for depot in depots:
        depot_id = int(depot["id"])
        depot_limits = checked.get(str(depot["code"]), {})
        rows: list[dict[str, Any]] = []
        for category in categories:
            category_id = int(category["id"])
            key = (depot_id, category_id)
            limit = depot_limits.get(str(category["code"]))
            by_status = current.get(key, {status: 0 for status in COUNTED_STATUSES})
            in_codes = moving_in.get(key, [])
            out_codes = moving_out.get(key, [])
            if (
                limit is None
                and not any(by_status.values())
                and not projected.get(key)
                and not in_codes
                and not out_codes
            ):
                continue
            rows.append(
                _category_row(
                    category, limit, by_status, projected.get(key, 0), in_codes, out_codes
                )
            )
        totals = _totals(rows)
        all_rows.extend(rows)
        depot_reports.append(
            {
                "depot_code": str(depot["code"]),
                "depot_name": str(depot["name"]),
                "depot_active": bool(depot["active"]),
                "categories": rows,
                "totals": totals,
                "over_capacity": bool(totals["over_capacity_categories"]),
                "projected_over_capacity": bool(totals["projected_over_capacity_categories"]),
            }
        )

    totals = _totals(all_rows)
    return {
        "depots": depot_reports,
        "totals": totals,
        "counted_statuses": list(COUNTED_STATUSES),
        "over_capacity": any(depot["over_capacity"] for depot in depot_reports),
        "projected_over_capacity": any(depot["projected_over_capacity"] for depot in depot_reports),
        "over_capacity_depots": [
            depot["depot_code"] for depot in depot_reports if depot["over_capacity"]
        ],
        "projected_over_capacity_depots": [
            depot["depot_code"] for depot in depot_reports if depot["projected_over_capacity"]
        ],
    }


def capacity_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a capacity report to one row per depot and category.

    The flat shape renders directly as CSV or a table. A mapping that
    did not come from :func:`capacity_report` is refused rather than
    guessed at.
    """
    depots = report.get("depots") if isinstance(report, Mapping) else None
    if not isinstance(depots, list):
        raise ValidationError("report must come from capacity_report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for depot in depots:
        if not isinstance(depot, Mapping) or not isinstance(depot.get("categories"), list):
            raise ValidationError("report must come from capacity_report", code="bad_report")
        for row in depot["categories"]:
            rows.append(
                {
                    "depot_code": depot["depot_code"],
                    "category_code": row["category_code"],
                    "limit": row["limit"],
                    "current": row["current"],
                    "transfers_in": row["transfers_in"],
                    "transfers_out": row["transfers_out"],
                    "projected": row["projected"],
                    "headroom": row["headroom"],
                    "projected_headroom": row["projected_headroom"],
                    "over_capacity": row["over_capacity"],
                    "projected_over_capacity": row["projected_over_capacity"],
                }
            )
    return rows
