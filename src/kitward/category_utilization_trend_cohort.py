"""Cohort loading for the category utilisation trend.

Reads the category register and every asset, loads the booked,
maintenance and transfer intervals overlapping the window, and
accumulates each scoped asset's exact exposure split into its
category-month and fleet-month buckets. Assets registered at or
after the window end, and retired or lost assets, are excluded
and counted; a depot filter narrows assets everywhere. The
report module owns validation, trend reading and assembly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.category_utilization_trend_reading import blank_month as _blank_month
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import Interval
from kitward.trend_support import clipped_intervals as _clipped
from kitward.trend_support import interval_seconds as _seconds
from kitward.trend_support import merged_intervals as _merged
from kitward.trend_support import subtract_intervals as _subtract

RENTABLE = ("available", "maintenance")


@dataclass(frozen=True)
class CohortData:
    """Loaded buckets and counts for one trend window."""

    categories: list[dict[str, Any]]
    buckets: dict[str, list[dict[str, Any]]]
    fleet_buckets: list[dict[str, Any]]
    asset_counts: dict[str, int]
    depots_seen: dict[str, set[str]]
    excluded_retired: int
    excluded_future: int
    scoped_assets: int


def load(
    store: Store,
    start: datetime,
    end: datetime,
    months: list[tuple[str, datetime, datetime, bool]],
    *,
    depot_filter: str | None = None,
) -> CohortData:
    """Accumulate category-month and fleet-month buckets; read-only."""
    bounds = (format_instant(end), format_instant(start))
    categories = store.fetch_all("SELECT code, name FROM categories ORDER BY code")
    asset_rows = store.fetch_all(
        "SELECT a.id AS asset_id, a.status AS status, a.created_at AS created_at, "
        "d.code AS depot_code, c.code AS category_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id JOIN categories c ON c.id = a.category_id "
        "ORDER BY a.code"
    )

    def intervals(query: str) -> dict[int, list[Interval]]:
        grouped: dict[int, list[Interval]] = {}
        for row in store.fetch_all(query, bounds):
            grouped.setdefault(int(row["asset_id"]), []).append(
                (parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
            )
        return grouped

    booked_raw = intervals(
        "SELECT rl.asset_id AS asset_id, r.starts_at AS starts_at, r.ends_at AS ends_at "
        "FROM reservation_lines rl JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ?"
    )
    maintenance = intervals(
        "SELECT asset_id, starts_at, ends_at FROM maintenance_orders "
        "WHERE status IN ('done', 'in_progress') AND starts_at < ? AND ends_at > ?"
    )
    transfers = intervals(
        "SELECT asset_id, starts_at, ends_at FROM transfers "
        "WHERE status IN ('received', 'in_transit') AND starts_at < ? AND ends_at > ?"
    )

    codes = [str(row["code"]) for row in categories]
    buckets = {code: [_blank_month() for _ in months] for code in codes}
    fleet_buckets = [_blank_month() for _ in months]
    asset_counts = dict.fromkeys(codes, 0)
    depots_seen: dict[str, set[str]] = {code: set() for code in codes}
    excluded_retired = excluded_future = scoped_assets = 0
    for asset in asset_rows:
        created = parse_instant(str(asset["created_at"]))
        if created >= end:
            excluded_future += 1
            continue
        if asset["status"] not in RENTABLE:
            excluded_retired += 1
            continue
        if depot_filter is not None and asset["depot_code"] != depot_filter:
            continue
        scoped_assets += 1
        asset_id, category = int(asset["asset_id"]), str(asset["category_code"])
        asset_counts[category] += 1
        depots_seen[category].add(str(asset["depot_code"]))
        exposure_start = max(start, created)
        booked = _merged(booked_raw.get(asset_id, []))
        for index, (_, segment_start, segment_end, _) in enumerate(months):
            span_start = max(segment_start, exposure_start)
            exposure = max(0, int((segment_end - span_start).total_seconds()))
            if not exposure:
                continue
            booked_pieces = _clipped(booked, span_start, segment_end)
            maintenance_pieces = _subtract(
                _clipped(maintenance.get(asset_id, []), span_start, segment_end), booked_pieces
            )
            transfer_pieces = _subtract(
                _clipped(transfers.get(asset_id, []), span_start, segment_end),
                _merged(booked_pieces + maintenance_pieces),
            )
            split = {
                "exposure": exposure,
                "booked": _seconds(booked_pieces),
                "maintenance": _seconds(maintenance_pieces),
                "transfer": _seconds(transfer_pieces),
            }
            split["idle"] = exposure - split["booked"] - split["maintenance"] - split["transfer"]
            lines = sum(
                1 for s, e in booked_raw.get(asset_id, []) if s < segment_end and e > span_start
            )
            for bucket in (buckets[category][index], fleet_buckets[index]):
                for key, value in split.items():
                    bucket[f"{key}_seconds"] += value
                bucket["asset_count"] += 1
                bucket["active_assets"] += 1 if split["booked"] else 0
                bucket["idle_assets"] += 0 if split["booked"] else 1
                bucket["reservation_lines"] += lines
    return CohortData(
        categories=categories,
        buckets=buckets,
        fleet_buckets=fleet_buckets,
        asset_counts=asset_counts,
        depots_seen=depots_seen,
        excluded_retired=excluded_retired,
        excluded_future=excluded_future,
        scoped_assets=scoped_assets,
    )
