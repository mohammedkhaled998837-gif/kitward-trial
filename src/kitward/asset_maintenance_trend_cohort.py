"""Cohort loading for the asset maintenance trend report.

Reads the workshop ledger once per report: order counts, done and
committed cost, and merged downtime seconds per asset-month, plus
the open scheduled/in-progress exposure per asset at the window
end. Orders count in the UTC month they start; downtime is the
merged seconds of ``done`` and ``in_progress`` orders clipped to
each month, so overlapping orders on one machine count once.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_months as _cohort_months
from kitward.trend_support import merged_seconds as merged_seconds

STATUSES = ("scheduled", "in_progress", "done", "cancelled")


blank_month = _blank_month_fn(
    ("orders", *STATUSES, "done_cost_cents committed_cost_cents max_cost_cents downtime_seconds"),
    head=lambda: {"kinds": {}, "intervals": []},
)


def month_bounds(
    starts: datetime, segments: list[tuple[int, int, int]]
) -> list[tuple[datetime, datetime]]:
    """Clipped [start, end) bounds for each segment, in order."""
    bounds: list[tuple[datetime, datetime]] = []
    cursor = starts
    for _year, _month, seconds in segments:
        finish = cursor + timedelta(seconds=seconds)
        bounds.append((cursor, finish))
        cursor = finish
    return bounds


def orders(
    store: Store,
    starts: datetime,
    ends: datetime,
    segments: list[tuple[int, int, int]],
) -> dict[str, list[dict[str, Any]]]:
    """Order counts, cost and downtime per asset-month."""
    rows = store.fetch_all(
        "SELECT assets.code AS asset_code, orders.kind AS kind, "
        "orders.starts_at AS starts_at, orders.ends_at AS ends_at, "
        "orders.status AS status, orders.cost_cents AS cost_cents "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "WHERE orders.starts_at < ? AND orders.ends_at > ? "
        "ORDER BY assets.code, orders.starts_at, orders.id",
        (format_instant(ends), format_instant(starts)),
    )
    month_index = {(year, month): pos for pos, (year, month, _) in enumerate(segments)}
    bounds = month_bounds(starts, segments)
    per_asset: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        months = _cohort_months(per_asset, row, len(segments), blank_month)
        order_start = parse_instant(str(row["starts_at"]))
        order_end = parse_instant(str(row["ends_at"]))
        status = str(row["status"])
        cost = int(row["cost_cents"])
        if starts <= order_start < ends:
            month = months[month_index[(order_start.year, order_start.month)]]
            month["orders"] += 1
            if status in STATUSES:
                month[status] += 1
            if status == "done":
                month["done_cost_cents"] += cost
                month["max_cost_cents"] = max(int(month["max_cost_cents"]), cost)
                kinds: dict[str, int] = month["kinds"]
                kind = str(row["kind"])
                kinds[kind] = kinds.get(kind, 0) + 1
            elif status in ("scheduled", "in_progress"):
                month["committed_cost_cents"] += cost
        if status in ("done", "in_progress"):
            for pos, (bound_start, bound_end) in enumerate(bounds):
                clip_start = max(order_start, bound_start)
                clip_end = min(order_end, bound_end)
                if clip_start < clip_end:
                    months[pos]["intervals"].append((clip_start, clip_end))
    for months in per_asset.values():
        for month in months:
            month["downtime_seconds"] = merged_seconds(month.pop("intervals"))
    return per_asset


def open_orders(store: Store, ends: datetime) -> dict[str, dict[str, int]]:
    """Scheduled/in-progress orders created before the end, per asset."""
    rows = store.fetch_all(
        "SELECT assets.code AS asset_code, orders.ends_at AS ends_at, "
        "orders.cost_cents AS cost_cents "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "WHERE orders.status IN ('scheduled', 'in_progress') "
        "AND orders.created_at < ?",
        (format_instant(ends),),
    )
    per_asset: dict[str, dict[str, int]] = {}
    for row in rows:
        entry = per_asset.setdefault(
            str(row["asset_code"]),
            {"open_orders": 0, "open_overdue": 0, "open_committed_cents": 0},
        )
        entry["open_orders"] += 1
        entry["open_committed_cents"] += int(row["cost_cents"])
        if parse_instant(str(row["ends_at"])) < ends:
            entry["open_overdue"] += 1
    return per_asset
