"""Data loading for depot rebalance suggestions.

Split from kitward.depot_transfer_suggestions at the loading seam:
the projected fleet, clipped demand and movable assets.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import depot_capacity
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

_COUNTED = depot_capacity.COUNTED_STATUSES
_LIVE = depot_capacity.LIVE_TRANSFER_STATUSES


def _fleet(store: Store) -> list[dict[str, Any]]:
    """One row per counted asset with its projected home depot.

    The projection mirrors :mod:`kitward.depot_capacity`: the
    destination of the latest live transfer wins, so a chained pair
    of moves lands the asset once. ``has_live_transfer`` marks assets
    already on the move, which are never offered again.
    """
    return store.fetch_all(
        "SELECT assets.id AS id, assets.code AS code, assets.status AS status, "
        "assets.category_id AS category_id, assets.depot_id AS depot_id, "
        "latest.to_depot_id AS to_depot_id, "
        "EXISTS (SELECT 1 FROM transfers live WHERE live.asset_id = assets.id "
        "AND live.status IN (?, ?)) AS has_live_transfer "
        "FROM assets LEFT JOIN transfers latest ON latest.id = ("
        "SELECT candidate.id FROM transfers candidate "
        "WHERE candidate.asset_id = assets.id AND candidate.status IN (?, ?) "
        "ORDER BY candidate.ends_at DESC, candidate.id DESC LIMIT 1"
        ") WHERE assets.status IN (?, ?) ORDER BY assets.code",
        (*_LIVE, *_LIVE, *_COUNTED),
    )


def _demand(
    store: Store, start: datetime, end: datetime, projected_depot: dict[int, int]
) -> dict[tuple[int, int], dict[str, Any]]:
    """Clipped demand seconds and peak concurrency per depot/category.

    Lines are attributed to the asset's projected depot. The peak is
    a sweep over clipped interval endpoints; an interval ending at
    the instant another starts does not overlap it.
    """
    rows = store.fetch_all(
        "SELECT rl.asset_id AS asset_id, a.category_id AS category_id, "
        "MAX(r.starts_at, ?) AS clipped_start, MIN(r.ends_at, ?) AS clipped_end "
        "FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') "
        "AND a.status IN (?, ?) AND r.starts_at < ? AND r.ends_at > ?",
        (
            format_instant(start),
            format_instant(end),
            *_COUNTED,
            format_instant(end),
            format_instant(start),
        ),
    )
    demand: dict[tuple[int, int], dict[str, Any]] = {}
    for row in rows:
        depot_id = projected_depot.get(int(row["asset_id"]))
        if depot_id is None:
            continue
        key = (depot_id, int(row["category_id"]))
        entry = demand.setdefault(key, {"seconds": 0, "lines": 0, "events": []})
        clipped_start = parse_instant(str(row["clipped_start"]))
        clipped_end = parse_instant(str(row["clipped_end"]))
        entry["seconds"] += int((clipped_end - clipped_start).total_seconds())
        entry["lines"] += 1
        entry["events"].append((clipped_start, 1))
        entry["events"].append((clipped_end, -1))
    for entry in demand.values():
        running = 0
        peak = 0
        # Ends (-1) sort before starts (+1) at the same instant.
        for _moment, delta in sorted(entry["events"], key=lambda event: (event[0], event[1])):
            running += delta
            peak = max(peak, running)
        entry["peak"] = peak
        del entry["events"]
    return demand


def _movable(store: Store, start: datetime, end: datetime, fleet: list[dict[str, Any]]) -> set[int]:
    """Asset ids that can actually be sent somewhere else.

    Available, not already transferring, not out on a rental, and
    with no booking or maintenance block overlapping the horizon.
    """
    blocked = {
        int(row["asset_id"])
        for row in store.fetch_all(
            "SELECT rl.asset_id AS asset_id FROM reservation_lines rl "
            "JOIN reservations r ON r.id = rl.reservation_id "
            "WHERE r.status IN ('confirmed', 'fulfilled') "
            "AND r.starts_at < ? AND r.ends_at > ? "
            "UNION SELECT asset_id FROM maintenance_orders "
            "WHERE status IN ('scheduled', 'in_progress') "
            "AND starts_at < ? AND ends_at > ? "
            "UNION SELECT rl.asset_id FROM reservation_lines rl "
            "JOIN rentals rent ON rent.reservation_id = rl.reservation_id "
            "WHERE rent.status = 'out'",
            (
                format_instant(end),
                format_instant(start),
                format_instant(end),
                format_instant(start),
            ),
        )
    }
    return {
        int(row["id"])
        for row in fleet
        if row["status"] == "available"
        and not row["has_live_transfer"]
        and int(row["id"]) not in blocked
    }
