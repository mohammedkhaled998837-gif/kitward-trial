"""Cohort loading for the depot utilisation trend: the depot and
asset register reads, the three set-based interval queries
(booked, maintenance, transfers), and the per-asset exact
exposure-split accumulation into depot-month and fleet-month
buckets with booked, then maintenance, then transfer priority.
Assets registered at or after the window end, and retired or
lost assets, are excluded and counted; a category filter narrows
the assets counted everywhere. Read-only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.category_utilization_trend_reading import Interval
from kitward.category_utilization_trend_reading import blank_month as _blank_month
from kitward.category_utilization_trend_reading import clipped as _clipped
from kitward.category_utilization_trend_reading import subtract as _subtract
from kitward.scoped_trend_support import interval_seconds as _seconds
from kitward.scoped_trend_support import merged_intervals as _merged
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

RENTABLE = ("available", "maintenance")


@dataclass(frozen=True)
class CohortData:
    depots: list[dict[str, Any]]
    buckets: dict[str, list[dict[str, Any]]]
    fleet_buckets: list[dict[str, Any]]
    asset_counts: dict[str, int]
    excluded_retired: int
    excluded_future: int
    scoped_assets: int


def load(
    store: Store,
    start: datetime,
    end: datetime,
    months: list[tuple[str, datetime, datetime, bool]],
    *,
    category_filter: str | None = None,
) -> CohortData:
    bounds = (format_instant(end), format_instant(start))
    depots = store.fetch_all("SELECT code, name, active FROM depots ORDER BY code")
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

    codes = [str(row["code"]) for row in depots]
    buckets = {code: [_blank_month() for _ in months] for code in codes}
    fleet_buckets = [_blank_month() for _ in months]
    asset_counts = dict.fromkeys(codes, 0)
    excluded_retired = excluded_future = scoped_assets = 0
    for asset in asset_rows:
        created = parse_instant(str(asset["created_at"]))
        if created >= end:
            excluded_future += 1
            continue
        if asset["status"] not in RENTABLE:
            excluded_retired += 1
            continue
        if category_filter is not None and asset["category_code"] != category_filter:
            continue
        scoped_assets += 1
        asset_id, depot = int(asset["asset_id"]), str(asset["depot_code"])
        asset_counts[depot] += 1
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
            for bucket in (buckets[depot][index], fleet_buckets[index]):
                for key, value in split.items():
                    bucket[f"{key}_seconds"] += value
                bucket["asset_count"] += 1
                bucket["active_assets"] += 1 if split["booked"] else 0
                bucket["idle_assets"] += 0 if split["booked"] else 1
                bucket["reservation_lines"] += lines
    return CohortData(
        depots=depots,
        buckets=buckets,
        fleet_buckets=fleet_buckets,
        asset_counts=asset_counts,
        excluded_retired=excluded_retired,
        excluded_future=excluded_future,
        scoped_assets=scoped_assets,
    )
