"""Cohort loading for the customer demand trend report."""

from __future__ import annotations

from datetime import datetime

from kitward.category_demand_trend import _month_segments
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def demand(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
    category: str | None,
) -> tuple[
    dict[str, list[int]],
    dict[str, list[set[int]]],
    dict[str, list[set[int]]],
    dict[str, list[set[tuple[int, int]]]],
    list[set[int]],
]:
    """Demand seconds, reservations, assets and lines per customer-month."""
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, customers.code AS customer_code, "
        "assets.id AS asset_id, reservations.starts_at AS starts_at, "
        "reservations.ends_at AS ends_at "
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN customers ON customers.id = reservations.customer_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE reservations.status IN ('confirmed', 'fulfilled') "
        "AND reservations.starts_at < ? AND reservations.ends_at > ? "
        "AND (? IS NULL OR depots.code = ?) "
        "AND (? IS NULL OR categories.code = ?)",
        (format_instant(ends), format_instant(starts), depot, depot, category, category),
    )
    count = len(month_index)
    seconds: dict[str, list[int]] = {}
    seen_reservations: dict[str, list[set[int]]] = {}
    seen_assets: dict[str, list[set[int]]] = {}
    seen_lines: dict[str, list[set[tuple[int, int]]]] = {}
    fleet_seen: list[set[int]] = [set() for _ in range(count)]
    for row in rows:
        clipped_start = max(parse_instant(str(row["starts_at"])), starts)
        clipped_end = min(parse_instant(str(row["ends_at"])), ends)
        if clipped_start >= clipped_end:
            continue
        code = str(row["customer_code"])
        reservation_id = int(row["reservation_id"])
        asset_id = int(row["asset_id"])
        per_month = seconds.setdefault(code, [0] * count)
        per_reservation = seen_reservations.setdefault(code, [set() for _ in range(count)])
        per_asset = seen_assets.setdefault(code, [set() for _ in range(count)])
        per_line = seen_lines.setdefault(code, [set() for _ in range(count)])
        for year, month, segment in _month_segments(clipped_start, clipped_end):
            position = month_index[(year, month)]
            per_month[position] += segment
            per_reservation[position].add(reservation_id)
            per_asset[position].add(asset_id)
            per_line[position].add((reservation_id, asset_id))
            fleet_seen[position].add(reservation_id)
    return seconds, seen_reservations, seen_assets, seen_lines, fleet_seen
