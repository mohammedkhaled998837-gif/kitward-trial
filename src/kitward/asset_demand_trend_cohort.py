"""Cohort loading for the asset demand trend report.

The register checks and set-based queries behind the report: depot and
category filter codes checked against the register, the assets in scope
with their current depot/category/status, and gross demand seconds with
distinct reservations per asset-month. Demand is gross clipped
asset-seconds of ``confirmed`` and ``fulfilled`` lines overlapping the
half-open window, each second attributed to the UTC month it falls in,
splitting lines at month boundaries, so asset months sum to the fleet
month and window total exactly. Overlapping lines on one asset both
count, and a hire spanning two assets counts once in each and once in
the fleet month.
"""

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
) -> tuple[dict[str, list[int]], dict[str, list[set[int]]], list[set[int]]]:
    """Gross demand seconds and distinct reservations per asset-month."""
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, assets.code AS asset_code, "
        "reservations.starts_at AS starts_at, reservations.ends_at AS ends_at "
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE reservations.status IN ('confirmed', 'fulfilled') "
        "AND reservations.starts_at < ? AND reservations.ends_at > ? "
        "AND (? IS NULL OR depots.code = ?) "
        "AND (? IS NULL OR categories.code = ?)",
        (
            format_instant(ends),
            format_instant(starts),
            depot,
            depot,
            category,
            category,
        ),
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
        code = str(row["asset_code"])
        per_month = seconds.setdefault(code, [0] * count)
        per_seen = seen.setdefault(code, [set() for _ in range(count)])
        for year, month, segment in _month_segments(clipped_start, clipped_end):
            position = month_index[(year, month)]
            per_month[position] += segment
            per_seen[position].add(int(row["reservation_id"]))
            fleet_seen[position].add(int(row["reservation_id"]))
    return seconds, seen, fleet_seen
