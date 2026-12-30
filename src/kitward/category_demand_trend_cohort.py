"""Cohort loading for the category demand trend report."""

from __future__ import annotations

from datetime import datetime

from kitward.asset_report_support import depot_filter as depot_filter
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import month_second_segments as month_segments


def demand(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
) -> tuple[dict[str, list[int]], dict[str, list[set[int]]], list[set[int]]]:
    """Demand seconds and distinct reservations per category-month."""
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, categories.code AS category_code, "
        "reservations.starts_at AS starts_at, reservations.ends_at AS ends_at "
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE reservations.status IN ('confirmed', 'fulfilled') "
        "AND reservations.starts_at < ? AND reservations.ends_at > ? "
        "AND (? IS NULL OR depots.code = ?)",
        (format_instant(ends), format_instant(starts), depot, depot),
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
        code = str(row["category_code"])
        per_month = seconds.setdefault(code, [0] * count)
        per_seen = seen.setdefault(code, [set() for _ in range(count)])
        for year, month, segment in month_segments(clipped_start, clipped_end):
            position = month_index[(year, month)]
            per_month[position] += segment
            per_seen[position].add(int(row["reservation_id"]))
            fleet_seen[position].add(int(row["reservation_id"]))
    return seconds, seen, fleet_seen
