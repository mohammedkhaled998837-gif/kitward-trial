"""Cohort loading for the customer demand trend report."""

from __future__ import annotations

from datetime import datetime

from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import demand_cohort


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
    seconds, seen, fleet_seen = demand_cohort(
        rows,
        starts,
        ends,
        month_index,
        "customer_code",
        (
            lambda row: int(row["reservation_id"]),
            lambda row: int(row["asset_id"]),
            lambda row: (int(row["reservation_id"]), int(row["asset_id"])),
        ),
    )
    return seconds, seen[0], seen[1], seen[2], fleet_seen
