"""Cohort loading for the depot demand trend.

Validation, trend reading and report assembly live in
``depot_demand_trend`` and ``depot_demand_trend_reading``; this module
owns the month splitting and the set-based demand query behind them.
"""

from __future__ import annotations

from datetime import datetime

from kitward.category_demand_trend_cohort import month_segments
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

__all__ = [
    "category_filter",
    "demand",
    "month_segments",
]


def category_filter(store: Store, category_code: str | None) -> str | None:
    if category_code is None:
        return None
    category = require_code(category_code, field="category_code")
    if store.fetch_one("SELECT id FROM categories WHERE code = ?", (category,)) is None:
        raise NotFoundError(f"no category with code {category!r}", code="category_not_found")
    return category


def demand(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    category: str | None,
) -> tuple[dict[str, list[int]], dict[str, list[set[int]]], list[set[int]]]:
    """Demand seconds and distinct reservations per depot-month."""
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, depots.code AS depot_code, "
        "reservations.starts_at AS starts_at, reservations.ends_at AS ends_at "
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "JOIN categories ON categories.id = assets.category_id "
        "WHERE reservations.status IN ('confirmed', 'fulfilled') "
        "AND reservations.starts_at < ? AND reservations.ends_at > ? "
        "AND (? IS NULL OR categories.code = ?)",
        (format_instant(ends), format_instant(starts), category, category),
    )
    count = len(month_index)
    seconds: dict[str, list[int]] = {}
    seen: dict[str, list[set[int]]] = {}
    fleet_seen: list[set[int]] = [set() for _ in range(count)]
    for row in rows:
        clipped_start = max(parse_instant(str(row["starts_at"])), starts)
        clipped_end = min(parse_instant(str(row["ends_at"])), ends)
        if clipped_start >= clipped_end:
            continue
        code = str(row["depot_code"])
        per_month = seconds.setdefault(code, [0] * count)
        per_seen = seen.setdefault(code, [set() for _ in range(count)])
        for year, month, segment in month_segments(clipped_start, clipped_end):
            position = month_index[(year, month)]
            per_month[position] += segment
            per_seen[position].add(int(row["reservation_id"]))
            fleet_seen[position].add(int(row["reservation_id"]))
    return seconds, seen, fleet_seen
